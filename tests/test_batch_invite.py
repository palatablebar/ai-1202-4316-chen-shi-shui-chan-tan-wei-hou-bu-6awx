import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from fishstalls.batch_invite import plan_batch
from fishstalls.batch_invite.contracts import Option, PreparedOrder, Registration
from fishstalls.batch_invite.scheduling import earliest_turn
from fishstalls.http_api import dispatch
from fishstalls.primitives import decode
from fishstalls.standby_invite.service import stored
from tests import Workspace

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'sample_data' / 'batch-invitations.json'


def scenario_document():
    return decode(FIXTURE.read_bytes())


def install_rollback_scenario(desk, doc, *, persist=False, role='operator', name='clerk',
                             allocate=True):
    """按工单夹具完成 登记->旧版发布->批前事件->封档换典->回退旧版->批量邀约。"""
    staged = desk.stage(doc['feed'])
    edition1 = desk.release({'batch': staged['batch'], 'expected': 0,
                             'aliases': doc['aliases'], 'at': doc['at']})
    for event in doc['pre_events']:
        desk.update(event)
    delta = desk.stage(doc['delta'])
    edition2 = desk.release({'batch': delta['batch'], 'expected': edition1['edition'],
                             'aliases': doc['aliases_next'], 'at': doc['at'] + 150})
    rollback = desk.restore({'expected': edition2['edition'], 'target': edition1['edition'],
                             'at': doc['at'] + 220})
    message = dict(doc['batch'])
    message['allocate'] = allocate
    message['persist_reservations'] = persist
    from fishstalls.desk import principal
    result = desk.lookup_many(message, principal(role, name))
    return edition1, edition2, rollback, result


class TestBatchInvitationScenario(Workspace):
    def setUp(self):
        super().setUp()
        self.doc = scenario_document()

    def plan(self, **kwargs):
        _, _, rollback, result = install_rollback_scenario(self.desk, self.doc, **kwargs)
        return rollback, result['allocation'], result

    def test_narrative_allocation_matches_work_order(self):
        # 高用电大户独占唯一可行的甲档早档；最早登记小户改派乙档；
        # 高功率但无替代的中户留空；贝壳两单同摊清场连排；错单单独退回。
        rollback, plan, result = self.plan()
        self.assertEqual(rollback['edition'], 3)
        self.assertEqual(rollback['suppressed'], ['east-sealed'])
        self.assertEqual(plan['edition'], 3)

        by_order = {a['order']: a for a in plan['assignments']}
        self.assertEqual(set(by_order), {
            'bo-o1-small-early', 'bo-o2-big-late', 'bo-o4-shell-corner', 'bo-o5-shell-late'})

        big = by_order['bo-o2-big-late']
        self.assertEqual(big['stall'], 'east-drain-primary')
        self.assertEqual((big['slot']['from'], big['slot']['until']), (1796179800, 1796190600))
        self.assertEqual(big['slot']['minutes'], 180)
        self.assertEqual(big['disposition'], 'INVITED')
        self.assertEqual(big['claim_position'], 1)

        small = by_order['bo-o1-small-early']
        self.assertEqual(small['stall'], 'east-drain-secondary')
        self.assertEqual((small['slot']['from'], small['slot']['until']), (1796177100, 1796180700))
        self.assertEqual(small['disposition'], 'INVITED_REASSIGNED')
        self.assertEqual(small['preferred_stall'], 'east-drain-primary')

        first_shell = by_order['bo-o4-shell-corner']
        second_shell = by_order['bo-o5-shell-late']
        self.assertEqual(first_shell['stall'], second_shell['stall'], 'south-dry-shell')
        self.assertEqual((first_shell['slot']['from'], first_shell['slot']['until']),
                         (1796177100, 1796180700))
        self.assertEqual((second_shell['slot']['from'], second_shell['slot']['until']),
                         (1796181180, 1796184780))
        gap = second_shell['slot']['from'] - first_shell['slot']['until']
        self.assertEqual(gap, 8 * 60)  # 正好一个 clean_buffer

        unassigned = {item['order']: item for item in plan['unassigned']}
        self.assertEqual(set(unassigned), {'bo-o3-medium-early'})
        self.assertEqual(unassigned['bo-o3-medium-early']['reason'], 'BATCH_CAPACITY_EXHAUSTED')

        self.assertEqual([e['request'] for e in result['errors']], ['bo-o6-bad-order'])
        self.assertEqual(result['errors'][0]['error'], 'INTEGER_OUT_OF_RANGE')
        self.assertEqual(result['errors'][0]['field'], 'power_w')
        self.assertEqual(plan['summary'], {
            **plan['summary'],
            'valid_orders': 5, 'invited': 4, 'reassigned': 1, 'unassigned': 1,
            'errors': 1, 'stalls_used': ['east-drain-primary', 'east-drain-secondary',
                                         'south-dry-shell'],
            'cleaning_and_min_duration_verified': True,
            'single_edition_for_whole_batch': True,
        })

    def test_fifo_baseline_reproduces_the_small_vendor_steals_scarce_stall(self):
        _, plan, _ = self.plan()
        baseline = plan['fifo_baseline']
        fifo_by_order = {item['order']: item for item in baseline['assignments']}
        # 纯登记先后：最早的小户凭统一版 LR 排位首选甲档并拿走唯一早档。
        self.assertEqual(fifo_by_order['bo-o1-small-early']['stall'], 'east-drain-primary')
        self.assertEqual((fifo_by_order['bo-o1-small-early']['slot']['from'],
                          fifo_by_order['bo-o1-small-early']['slot']['until']),
                         (1796179800, 1796190600))
        fifo_unassigned = {item['order'] for item in baseline['unassigned']}
        self.assertIn('bo-o2-big-late', fifo_unassigned)
        self.assertIn('bo-o3-medium-early', fifo_unassigned)
        # 主策略与 FIFO 的关键差异正是大户被优先保护、小户被改派。
        policy_stalls = {a['order']: a['stall'] for a in plan['assignments']}
        self.assertEqual(policy_stalls['bo-o2-big-late'], 'east-drain-primary')
        self.assertEqual(policy_stalls['bo-o1-small-early'], 'east-drain-secondary')

    def test_pre_batch_occupied_and_sealed_stalls_never_receive_invites(self):
        _, plan, _ = self.plan()
        used = {a['stall'] for a in plan['assignments']}
        self.assertNotIn('east-sealed', used)
        self.assertNotIn('east-drain-full', used)
        self.assertIn('east-sealed', {item['stall'] for item in plan['scope']['sealed_or_withdrawn']})
        self.assertIn('east-drain-full', plan['scope']['pre_batch_occupied_stalls'])

        # 回退后封档仍保留撤回墓碑，且不在当前版行集合中。
        from fishstalls.market_sessions.service import head
        with self.desk.store.transaction() as conn:
            current = head(conn)
            self.assertEqual(current.number, 3)
            self.assertNotIn('east-sealed', current.rows)
            self.assertEqual(current.tombstones['east-sealed'], 2)

        # 批前全天占用的丙档在任何订单上都排不出时段（M5 已置为排除）。
        schedule = plan['stall_schedule']['east-drain-full']
        self.assertEqual([row['source'] for row in schedule], ['pre_batch'])

    def test_whole_batch_uses_one_rolled_back_edition_for_lr_and_ranking(self):
        _, _, result = self.plan()
        self.assertEqual(result['edition'], 3)
        good = [decision for decision in result['decisions'] if 'versions' in decision]
        self.assertEqual(len(good), 5)
        for receipt in good:
            self.assertEqual(set(receipt['versions'].values()), {3})
        # 回退到旧词典：新词典的“复核”目标不得泄漏进本批改写。
        small_receipt = next(d for d in good if d['request'] == 'bo-o1-small-early')
        self.assertNotIn('复核', small_receipt['query']['effective'])
        self.assertIn('东排', small_receipt['query']['effective'])

    def test_bad_order_is_returned_separately_and_good_receipts_are_persisted(self):
        self.plan(name='audit-clerk')
        owner = ':'.join((self.reader.market, 'operator', 'audit-clerk'))
        with self.desk.store.transaction() as conn:
            for request in ('bo-o1-small-early', 'bo-o2-big-late', 'bo-o4-shell-corner'):
                self.assertIsNotNone(stored(conn, owner, request), request)
            self.assertIsNone(stored(conn, owner, 'bo-o6-bad-order'))

    def test_persisted_invitation_reservations_pass_capacity_rules(self):
        _, plan, _ = self.plan(persist=True)
        with self.desk.store.transaction() as conn:
            rows = conn.execute(
                "SELECT target, report FROM service_events WHERE event_id LIKE 'batch-invite:%' "
                "ORDER BY target, sequence").fetchall()
        persisted = {(row['target'], json.loads(row['report'])['request']) for row in rows}
        for assignment in plan['assignments']:
            self.assertIn((assignment['stall'], assignment['order']), persisted)
        # 邀约事件按原事件键重放时幂等返回，且不会重复做容量占用。
        first = plan['assignments'][0]
        replay_event = {
            'event': f"batch-invite:{self.doc['batch']['batch']}:{first['order']}:{first['stall']}",
            'target': first['stall'], 'revision': first['revision'], 'kind': 'reservation',
            'at': self.doc['at'],
            'data': {'opens': first['slot']['from'], 'closes': first['slot']['until'],
                     'request': first['order']},
        }
        self.assertEqual(self.desk.update(replay_event)['replayed'], True)

    def test_existing_batch_endpoint_without_allocation_flag_keeps_legacy_shape(self):
        self.install_catalog()
        self.install_observations()
        normal = self.case['normal']
        mixed = self.desk.lookup_many(
            {'queries': [{**normal, 'query': 'unexpectedword ' * 12, 'request': 'not-in-domain'},
                         normal]}, self.reader)
        self.assertEqual(set(mixed), {'decisions', 'edition'})
        self.assertEqual(mixed['decisions'][1], self.desk.lookup(normal, self.reader))

    def test_http_batch_allocation_and_dedicated_work_order_routes(self):
        install_rollback_scenario(self.desk, self.doc)
        status, answer = dispatch(self.desk, 'POST', '/api/match-stall/batch',
                                  {**self.doc['batch'], 'persist_reservations': False})
        self.assertEqual(status, 200)
        self.assertEqual(answer['edition'], 3)
        self.assertEqual(answer['summary']['invited'], 4)
        self.assertEqual(len(answer['errors']), 1)

        work_order = {'batch': 'http-two-order-work', 'at': self.doc['at'],
                      'persist_reservations': False,
                      'orders': [self.doc['batch']['queries'][3],  # 大户 O2
                                 self.doc['batch']['queries'][0]]}  # 早小 O1
        status, work = dispatch(self.desk, 'POST', '/api/match-stall/batch-invite', work_order)
        self.assertEqual(status, 200)
        self.assertEqual(work['summary']['invited'], 2)
        by_order = {a['order']: a for a in work['allocation']['assignments']}
        self.assertEqual(by_order['bo-o2-big-late']['stall'], 'east-drain-primary')
        self.assertEqual(by_order['bo-o1-small-early']['stall'], 'east-drain-secondary')

        status, routes = dispatch(self.desk, 'GET', '/routes')
        self.assertEqual(status, 200)
        self.assertIn('POST /api/match-stall/batch-invite', routes['reads'])

    def test_cli_batch_invite_reads_work_order_file(self):
        install_rollback_scenario(self.desk, self.doc)
        with tempfile.TemporaryDirectory() as directory:
            request_path = Path(directory) / 'batch.json'
            message = dict(self.doc['batch'])
            message['persist_reservations'] = False
            request_path.write_text(json.dumps(message, ensure_ascii=False), encoding='utf-8')
            completed = subprocess.run(
                [sys.executable, '-m', 'fishstalls', '--db', str(self.path),
                 'batch-invite', '--input', str(request_path), '--role', 'operator'],
                cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(ROOT / 'src'),
                               'PYTHONDONTWRITEBYTECODE': '1'},
                capture_output=True, check=True, text=True)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload['edition'], 3)
        self.assertEqual(payload['summary']['invited'], 4)
        self.assertEqual(len(payload['errors']), 1)

    def test_scenario_runner_script_writes_plan_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / 'plan.json'
            db = Path(directory) / 'desk.sqlite3'
            completed = subprocess.run(
                [sys.executable, str(ROOT / 'scripts' / 'run_batch_scenario.py'),
                 '--input', str(FIXTURE), '--out', str(out), '--db', str(db)],
                cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            artifact = json.loads(out.read_text(encoding='utf-8'))
            self.assertEqual(artifact['batch_result']['allocation']['summary']['invited'], 4)


class TestSchedulerAndPlannerUnits(Workspace):
    def test_earliest_turn_enforces_buffer_minimum_and_half_open_touch(self):
        stall = {'opens': 0, 'closes': 10 * 3600,
                 'fields': {'clean_buffer': 10, 'min_hours': 1, 'power_w': 100, 'stall_fee': 1}}
        seller = SimpleNamespace(start=3600, end=5 * 3600, market_buffer=0)
        # 无占用：从请求起点排一个最短小时档。
        self.assertEqual(earliest_turn(stall, seller, ()), (3600, 7200))
        # 批前占用 [1:00,2:00)，两侧各留 10 分钟：候选最早 2:10 起。
        turn = earliest_turn(stall, seller, [(3600, 7200)])
        self.assertEqual(turn, (7800, 11400))
        # 窗口连摊位端余量加一个最短档都放不下 -> None（留空）。
        tight = SimpleNamespace(start=0, end=3000, market_buffer=0)
        self.assertIsNone(earliest_turn(stall, tight, ()))
        # 首尾相接且恰好满足清场间隔（半开边界）允许连排。
        seller2 = SimpleNamespace(start=0, end=4 * 3600, market_buffer=10)
        self.assertEqual(earliest_turn(stall, seller2, [(0, 3600)]), (4200, 7800))

    def _option(self, order_request, stall_row, *, lr_rank=0, business_index=0):
        seller = SimpleNamespace(start=0, end=3600, market_buffer=0)
        return Option(stall=stall_row['key'], revision=1, group='g', label=stall_row['key'],
                      lr_rank=lr_rank, business_index=business_index,
                      slot_from=0, slot_until=3600, fee=1.0, spare_power_w=0,
                      clean_buffer_minutes=stall_row['fields']['clean_buffer'],
                      min_hours=stall_row['fields']['min_hours'], row=stall_row, seller=seller)

    def _order(self, request, registered_at, seq, power, options):
        registration = Registration(request=request, registered_at=registered_at, seq=seq,
                                   vendor_name=request, tier='small', power_w=power)
        return PreparedOrder(index=seq, raw={}, registration=registration,
                             seller=SimpleNamespace(start=0, end=3600, market_buffer=0),
                             options=tuple(options), receipt={})

    def test_priority_greedy_protects_high_power_and_reassigns_early_small(self):
        scarce = {'key': 'scarce-east-drain', 'opens': 0, 'closes': 100000,
                  'fields': {'clean_buffer': 0, 'min_hours': 1, 'power_w': 1600, 'stall_fee': 1}}
        alternative = {'key': 'alt-drain', 'opens': 0, 'closes': 100000,
                       'fields': {'clean_buffer': 0, 'min_hours': 1, 'power_w': 800, 'stall_fee': 1}}
        early_small = self._order('early-small', 100, 1, 100,
                                  [self._option('early-small', scarce, lr_rank=0),
                                   self._option('early-small', alternative, lr_rank=1)])
        medium = self._order('mid-early', 200, 2, 500,
                             [self._option('mid-early', scarce, lr_rank=0)])
        late_big = self._order('late-big', 300, 3, 1500,
                               [self._option('late-big', scarce, lr_rank=0)])
        plan = plan_batch([early_small, medium, late_big], batch_id='unit', at=0,
                          edition_number=1, edition_stamp='s')
        by_order = {a['order']: a for a in plan['assignments']}
        # 主张顺序：late-big(1500) -> mid-early(500) -> early-small(100)。
        self.assertEqual(plan['claim_order'], ['late-big', 'mid-early', 'early-small'])
        self.assertEqual(by_order['late-big']['stall'], 'scarce-east-drain')
        self.assertNotIn('mid-early', by_order)
        unassigned = {u['order']: u['reason'] for u in plan['unassigned']}
        self.assertEqual(unassigned['mid-early'], 'BATCH_CAPACITY_EXHAUSTED')
        self.assertEqual(by_order['early-small']['stall'], 'alt-drain')
        self.assertEqual(by_order['early-small']['disposition'], 'INVITED_REASSIGNED')
        # FIFO 基线里最早小户先占稀缺摊，大户被留空——工单所述反例。
        fifo = {a['order']: a['stall'] for a in plan['fifo_baseline']['assignments']}
        self.assertEqual(fifo['early-small'], 'scarce-east-drain')
        self.assertIn('late-big', {u['order'] for u in plan['fifo_baseline']['unassigned']})
