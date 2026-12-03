#!/usr/bin/env python3
"""重放 sample_data/batch-invitations.json 描述的早市批量候补工单。

流程：登记摊位 -> 发布旧版词典 -> 写入批前占用 -> 增量封档+换词典发布
-> 回退旧版 -> 走**现有** ``POST /api/match-stall/batch`` 对应的
``Desk.lookup_many``（带 ``allocate``）出全批邀约 -> 写出可对账的
``outputs/batch-invitation-plan.json``。

用法：
    python3 scripts/run_batch_scenario.py [--input sample_data/batch-invitations.json]
                                         [--out outputs/batch-invitation-plan.json]
                                         [--db state/batch-invite.sqlite3]
"""

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from fishstalls.desk import Desk, principal  # noqa: E402
from fishstalls.primitives import decode  # noqa: E402


def load(path: Path):
    return decode(path.read_bytes())


def run(plan_doc: dict, db_path: Path):
    desk = Desk(db_path)
    staged = desk.stage(plan_doc['feed'])
    edition1 = desk.release({
        'batch': staged['batch'], 'expected': 0,
        'aliases': plan_doc['aliases'], 'at': plan_doc['at'],
    })
    pre_signals = [desk.update(event) for event in plan_doc['pre_events']]

    delta_import = desk.stage(plan_doc['delta'])
    edition2 = desk.release({
        'batch': delta_import['batch'], 'expected': edition1['edition'],
        'aliases': plan_doc['aliases_next'], 'at': plan_doc['at'] + 150,
    })
    rollback = desk.restore({
        'expected': edition2['edition'], 'target': edition1['edition'],
        'at': plan_doc['at'] + 220,
    })

    batch_message = dict(plan_doc['batch'])
    # 走现有批量候补接口；allocate 开启跨单排位与邀约计划。
    result = desk.lookup_many(batch_message, principal('operator', 'market-clerk'))

    return {
        'setup': {
            'initial_import': {'batch': staged['batch'], 'accepted': staged['accepted'],
                               'quarantine': staged['quarantine']},
            'edition1': edition1['edition'],
            'pre_signals': pre_signals,
            'delta_import': {'batch': delta_import['batch'], 'accepted': delta_import['accepted']},
            'edition2': edition2['edition'],
            'rollback': {'edition': rollback['edition'], 'restored_from': rollback['restored_from'],
                         'suppressed': rollback['suppressed']},
        },
        'batch_result': result,
    }


def summarize(document: dict) -> list[str]:
    result = document['batch_result']
    plan = result['allocation']
    lines = [
        f"批次 {plan['batch']}：固定版号 edition={plan['edition']} stamp={plan['edition_stamp'][:12]}",
        f"主张顺序（高用电优先、登记次序兜底）：{', '.join(plan['claim_order'])}",
        '',
        '出邀约：',
    ]
    for assignment in plan['assignments']:
        slot = assignment['slot']
        lines.append(
            f"  - {assignment['order']} {assignment['vendor']}({assignment['tier']},"
            f"{assignment['power_w']}W,登记#{assignment['seq']}) -> "
            f"{assignment['stall']}({assignment['label']}) "
            f"{slot['from']}~{slot['until']} ({slot['minutes']}分钟) "
            f"[{assignment['disposition']}] {assignment['note']}")
    lines.append('')
    lines.append('留空：')
    for item in plan['unassigned']:
        lines.append(f"  - {item['order']} {item['vendor']}：{item['reason']} —— {item['note']}")
    lines.append('')
    lines.append('错单单独退回：')
    for error in result['errors']:
        lines.append(f"  - {error['request']}：{error['error']}"
                     + (f" field={error['field']}" if error.get('field') else ''))
    baseline = plan['fifo_baseline']
    lines.append('')
    lines.append('纯登记 FIFO 基线对照：')
    for item in baseline['assignments']:
        lines.append(f"  - FIFO {item['order']} -> {item['stall']} "
                     f"{item['slot']['from']}~{item['slot']['until']}")
    for item in baseline['unassigned']:
        lines.append(f"  - FIFO {item['order']} 未排上：{item['reason']}")
    summary = plan['summary']
    lines.append('')
    lines.append(f"汇总：有效单 {summary['valid_orders']}，邀约 {summary['invited']}，"
                 f"改派 {summary['reassigned']}，留空 {summary['unassigned']}，"
                 f"错单 {summary['errors']}，用摊 {', '.join(summary['stalls_used'])}")
    return lines


def render_sheet(plan_doc: dict, document: dict) -> str:
    """生成场务员可读的邀约单（Markdown）。"""
    from datetime import datetime, timezone, timedelta

    cst = timezone(timedelta(hours=8))
    plan = document['batch_result']['allocation']

    def clock(epoch: int) -> str:
        return datetime.fromtimestamp(epoch, cst).strftime('%H:%M')

    lines = [
        f"# 晨市水产批量候补邀约单（{plan['batch']}）",
        '',
        f"- 批次时刻：{datetime.fromtimestamp(plan['at'], cst).strftime('%Y-%m-%d %H:%M')} CST",
        f"- 全批固定版号：edition={plan['edition']}（回退旧版后同一版做似然比召回与排位）",
        f"- 策略：{plan['policy']}（高用电户优先，同权重按登记先后；容量不足改派或留空）",
        '',
        '## 邀约明细（按登记先后）',
        '',
        '| 登记# | 商贩 | 规模/用电 | 摊位 | 档位 | 邀约时段 | 时长 | 处置 | 说明 |',
        '|---|---|---|---|---|---|---|---|---|',
    ]
    by_order = {a['order']: a for a in plan['assignments']}
    for order_id in plan['registration_order']:
        if order_id in {e['request'] for e in document['batch_result']['errors']}:
            continue
        item = by_order.get(order_id)
        if item is None:
            unassigned = next(u for u in plan['unassigned'] if u['order'] == order_id)
            lines.append(f"| {unassigned['seq']} | {unassigned['vendor']} | "
                         f"{unassigned['tier']}/{unassigned['power_w']}W | — | — | — | — | "
                         f"留空：{unassigned['reason']} | {unassigned['note']} |")
            continue
        slot = item['slot']
        lines.append(
            f"| {item['seq']} | {item['vendor']} | {item['tier']}/{item['power_w']}W | "
            f"{item['stall']} | {item['label']} | {clock(slot['from'])}-{clock(slot['until'])} | "
            f"{slot['minutes']}分钟 | {item['disposition']} | {item['note']} |")
    lines += ['', '## 错单（单独退回）', '']
    for error in document['batch_result']['errors']:
        lines.append(f"- `{error['request']}`：{error['error']}"
                     + (f"（字段 {error['field']}）" if error.get('field') else ''))
    lines += ['', '## 摊档时段台账（含批前已占与清场间隔）', '']
    for stall, rows in plan['stall_schedule'].items():
        lines.append(f"### {stall}")
        for row in rows:
            source = '批前已占' if row['source'] == 'pre_batch' else '本批邀约'
            lines.append(f"- {source} `{row['request']}`：{clock(row['opens'])}-{clock(row['closes'])}")
    scope = plan['scope']
    lines += ['', '## 召回范围排除', '']
    for sealed in scope['sealed_or_withdrawn']:
        lines.append(f"- 封档/撤回不进召回：`{sealed['stall']}`（revision {sealed['revision']}，回退后墓碑保留）")
    for stall in scope['pre_batch_occupied_stalls']:
        lines.append(f"- 批前已占台账：`{stall}`（邀约与该占用之间保留清场余量）")
    summary = plan['summary']
    lines += ['', '## 汇总', '',
              f"有效单 {summary['valid_orders']}；出邀约 {summary['invited']}（改派 {summary['reassigned']}）；"
              f"留空 {summary['unassigned']}；错单 {summary['errors']}；"
              f"用摊：{', '.join(summary['stalls_used'])}。",
              '',
              '> 对照：纯登记 FIFO 基线会让最早登记的小户拿走东排甲档唯一早档、'
              '使高用电大户海盛无摊可排；本计划按工单优先保护高用电户并把早登记小户改派乙档。']
    return '\n'.join(lines) + '\n'


def check_expectations(plan_doc: dict, document: dict) -> list[str]:
    expect = plan_doc.get('expect', {})
    plan = document['batch_result']['allocation']
    failures = []
    if expect.get('restored_edition') and plan['edition'] != expect['restored_edition']:
        failures.append(f"edition {plan['edition']} != {expect['restored_edition']}")
    rolled = document['setup']['rollback']
    if rolled['suppressed'] != expect.get('sealed_suppressed'):
        failures.append(f"suppressed {rolled['suppressed']} != {expect.get('sealed_suppressed')}")
    by_order = {a['order']: a for a in plan['assignments']}
    for order, wanted in expect.get('assignments', {}).items():
        actual = by_order.get(order)
        if actual is None:
            failures.append(f"missing assignment for {order}")
            continue
        checks = {
            'stall': actual['stall'],
            'disposition': actual['disposition'],
            'from': actual['slot']['from'],
            'until': actual['slot']['until'],
        }
        for field, wanted_value in wanted.items():
            if checks.get(field) != wanted_value:
                failures.append(f"{order}.{field}={checks.get(field)} != {wanted_value}")
    unassigned = {item['order'] for item in plan['unassigned']}
    for order in expect.get('unassigned', []):
        if order not in unassigned:
            failures.append(f"expected {order} unassigned")
    errors = {(e['request'], e['error'], e.get('field')) for e in document['batch_result']['errors']}
    for wanted_error in expect.get('errors', []):
        triple = (wanted_error['request'], wanted_error['error'], wanted_error.get('field'))
        if triple not in errors:
            failures.append(f"missing error {triple}; got {errors}")
    baseline_unassigned = {item['order'] for item in plan['fifo_baseline']['unassigned']}
    for order in expect.get('fifo_baseline_unassigned_contains', []):
        if order not in baseline_unassigned:
            failures.append(f"FIFO baseline should leave {order} unassigned")
    return failures


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=ROOT / 'sample_data' / 'batch-invitations.json')
    parser.add_argument('--out', type=Path, default=ROOT / 'outputs' / 'batch-invitation-plan.json')
    parser.add_argument('--sheet', type=Path, default=None,
                        help='可读邀约单 Markdown 路径，默认与 --out 同目录同名 .md')
    parser.add_argument('--db', type=Path, default=None)
    args = parser.parse_args(argv)

    plan_doc = load(args.input)
    sheet_path = args.sheet or args.out.with_suffix('.md')
    if args.db is not None:
        db_path = args.db
        db_path.parent.mkdir(parents=True, exist_ok=True)
        cleanup = None
    else:
        directory = tempfile.TemporaryDirectory(prefix='batch-invite-')
        db_path = Path(directory.name) / 'desk.sqlite3'
        cleanup = directory

    document = run(plan_doc, db_path)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2),
                        encoding='utf-8')
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet_path.write_text(render_sheet(plan_doc, document), encoding='utf-8')

    print('\n'.join(summarize(document)))
    failures = check_expectations(plan_doc, document)
    print('')
    if failures:
        print('EXPECTATION CHECK FAILED:')
        for failure in failures:
            print(f'  - {failure}')
        if cleanup is not None:
            cleanup.cleanup()
        return 1
    print(f'EXPECTATION CHECK PASSED；计划已写入 {args.out}；邀约单已写入 {sheet_path}')
    if cleanup is not None:
        cleanup.cleanup()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
