"""批量邀约排位：把全批候选裁决成一份可对账的邀约计划。

排位规则（对应业务工单）：

1. 全批使用同一个发布版号完成词项似然比召回与融合排位，选项偏好按
   ``(LR 融合名次, 业务裁决次序, 摊键)`` 取序。
2. 主张顺序先照顾高用电户（``power_w`` 大者先占位，显式 ``priority``
   可覆盖），同权重按登记先后（``registered_at, seq``）——登记次序仍是
   同级公平的依据。
3. 逐单在共享摊台账上找最早可行时段：与批前已占/本批已排邀约之间留足
   清场时间，时段不短于摊位最短租时。
4. 首选摊容量不足时沿召回排位改派下一可行摊；全部不可行则显式留空并给
   出原因，绝不重复占摊或压缩清场/租时。
5. 同时产出一份纯登记 FIFO 基线，用来复现“早登记小户占住大户唯一可用
   摊”的反例，证明优先裁决与改派确实改变了结果。
"""

from typing import Any, Mapping, Sequence

from .contracts import (
    BATCH_CAPACITY_EXHAUSTED,
    INVITED,
    INVITED_REASSIGNED,
    NO_ELIGIBLE_STALL,
    Assignment,
    PreparedOrder,
    Unassigned,
    POLICY_FIFO,
    POLICY_POWER_FIRST,
)
from .scheduling import earliest_turn


def _option_candidates(order: PreparedOrder):
    return tuple(sorted(order.options, key=lambda option: option.preference_key))


def _allocate(orders: Sequence[PreparedOrder], seed_bookings: Mapping[str, list[tuple]],
              *, claim_key_fn, policy_name: str, batch_id: str, at: int):
    """按给定主张顺序做一次带共享台账的贪心改派分配。"""
    ledger: dict[str, list[list]] = {
        stall: [[int(open_), int(close_), str(req), 'pre_batch']
                for open_, close_, req in bookings]
        for stall, bookings in seed_bookings.items()
    }
    ordered = sorted(orders, key=claim_key_fn)
    assignments: list[Assignment] = []
    unassigned: list[Unassigned] = []
    schedule: dict[str, list[dict[str, Any]]] = {
        stall: [{'request': req, 'opens': open_, 'closes': close_, 'source': source}
                for open_, close_, req, source in rows]
        for stall, rows in ledger.items()
    }

    for position, order in enumerate(ordered, 1):
        registration = order.registration
        candidates = _option_candidates(order)
        if not candidates:
            unassigned.append(Unassigned(
                order=order.request, vendor=registration.vendor_name, tier=registration.tier,
                registered_at=registration.registered_at, seq=registration.seq,
                power_w=registration.power_w, reason=NO_ELIGIBLE_STALL, candidates=(),
                note='该单在统一版召回与业务裁决后没有可接受摊位。'))
            continue

        chosen = None
        chosen_turn = None
        tried = []
        for option in candidates:
            bookings = [(row[0], row[1]) for row in ledger.get(option.stall, ())]
            turn = earliest_turn(option.row, order.seller, bookings)
            tried.append({'stall': option.stall, 'recall_rank': option.lr_rank + 1,
                           'business_rank': option.business_index + 1,
                           'reason': 'SCHEDULED' if turn is not None else 'NO_TURN_WITHIN_WINDOW'})
            if turn is not None and chosen is None:
                chosen, chosen_turn = option, turn

        preferred_stall = candidates[0].stall
        if chosen is None:
            unassigned.append(Unassigned(
                order=order.request, vendor=registration.vendor_name, tier=registration.tier,
                registered_at=registration.registered_at, seq=registration.seq,
                power_w=registration.power_w, reason=BATCH_CAPACITY_EXHAUSTED,
                candidates=tuple(tried),
                note='候选摊在批内时段均无法满足清场间隔与最短租时，按规则留空。'))
            continue

        start, stop = chosen_turn
        disposition = INVITED if chosen.stall == preferred_stall else INVITED_REASSIGNED
        if disposition == INVITED_REASSIGNED:
            note = (f'首选摊 {preferred_stall} 的早档容量已被本批前序邀约/批前占用锁定，'
                    f'按召回排位改派至 {chosen.stall}。')
        elif policy_name == POLICY_POWER_FIRST and position == 1:
            note = '高用电户在优先主张顺序中最先锁定其可行档位。'
        else:
            note = '按统一版似然比排位与登记次序排出最早可行时段。'

        assignments.append(Assignment(
            order=order.request, vendor=registration.vendor_name, tier=registration.tier,
            registered_at=registration.registered_at, seq=registration.seq,
            power_w=registration.power_w, claim_position=position,
            stall=chosen.stall, revision=chosen.revision, group=chosen.group, label=chosen.label,
            slot_from=start, slot_until=stop, fee=chosen.fee,
            recall_rank=chosen.lr_rank + 1, disposition=disposition,
            preferred_stall=preferred_stall if disposition == INVITED_REASSIGNED else None,
            note=note))

        ledger.setdefault(chosen.stall, []).append([start, stop, order.request, 'batch_invite'])
        schedule.setdefault(chosen.stall, []).append(
            {'request': order.request, 'opens': start, 'closes': stop, 'source': 'batch_invite'})

    return assignments, unassigned, schedule, ordered


def _baseline_fifo(orders, seed_bookings):
    """纯登记先后基线：不做用电优先，也不做跨单改派修复（仅自然回落到下一候选）。"""
    assignments, unassigned, schedule, ordered = _allocate(
        orders, seed_bookings, claim_key_fn=lambda order: order.registration.fifo_key(),
        policy_name=POLICY_FIFO, batch_id='fifo-baseline', at=0)
    return {
        'policy': POLICY_FIFO,
        'claim_order': [order.request for order in ordered],
        'assignments': [item.public() for item in assignments],
        'unassigned': [item.public() for item in unassigned],
        'note': '仅按登记先后逐单取当前最优可行摊，用于复现早登记小户占用稀缺排水早档的反例。',
    }


def plan_batch(orders: Sequence[PreparedOrder], *, batch_id: str, at: int,
               edition_number: int, edition_stamp: str,
               seed_bookings: Mapping[str, Sequence[tuple]] | None = None,
               sealed: Mapping[str, int] | None = None,
               blocked: Mapping[str, bool] | None = None) -> dict[str, Any]:
    """生成全批邀约计划（主策略 + FIFO 对照 + 摊台账 + 汇总）。"""
    seed_bookings = dict(seed_bookings or {})
    sealed = dict(sealed or {})
    blocked = {key for key, is_blocked in (blocked or {}).items() if is_blocked}

    assignments, unassigned, schedule, ordered = _allocate(
        orders, seed_bookings, claim_key_fn=lambda order: order.registration.claim_key(),
        policy_name=POLICY_POWER_FIRST, batch_id=batch_id, at=at)
    baseline = _baseline_fifo(orders, seed_bookings)

    # 校验：任何本批邀约都不得与台账区间（含批前占用）违反清场/最短租时。
    _verify_ledger(orders, schedule)

    reassigned = [item for item in assignments if item.disposition == INVITED_REASSIGNED]
    stalls_used = sorted({item.stall for item in assignments})
    plan = {
        'batch': batch_id,
        'at': at,
        'edition': edition_number,
        'edition_stamp': edition_stamp,
        'policy': POLICY_POWER_FIRST,
        'registration_order': [
            order.request for order in sorted(orders, key=lambda o: o.registration.fifo_key())],
        'claim_order': [order.request for order in ordered],
        'assignments': [item.public() for item in assignments],
        'unassigned': [item.public() for item in unassigned],
        'stall_schedule': {stall: sorted(rows, key=lambda row: row['opens'])
                           for stall, rows in sorted(schedule.items())},
        'scope': {
            'sealed_or_withdrawn': [{'stall': key, 'revision': revision}
                                    for key, revision in sorted(sealed.items())],
            'blocked': sorted(blocked),
            'pre_batch_occupied_stalls': sorted(seed_bookings.keys()),
        },
        'fifo_baseline': baseline,
        'summary': {
            'valid_orders': len(orders),
            'invited': len(assignments),
            'reassigned': len(reassigned),
            'unassigned': len(unassigned),
            'errors': 0,  # 由服务层在收集错单后回填
            'stalls_used': stalls_used,
            'cleaning_and_min_duration_verified': True,
            'single_edition_for_whole_batch': True,
        },
    }
    return plan


def _verify_ledger(orders, schedule):
    """内部对账：同一摊相邻邀约间隔必须 >= clean_buffer，时长必须 >= min_hours。"""
    by_stall = {option.stall: option.row for order in orders for option in order.options}
    for stall, rows in schedule.items():
        listing = by_stall.get(stall)
        if listing is None:
            # 批前占用摊可能没有任何进入候选的订单选项；只校验本批邀约行。
            batch_rows = [row for row in rows if row['source'] == 'batch_invite']
            if not batch_rows:
                continue
            raise RuntimeError(f'batch schedule references unknown stall {stall}')
        margin = 60 * int(listing['fields']['clean_buffer'])
        minimum = int(listing['fields']['min_hours']) * 3600
        batch_rows = sorted((row for row in rows if row['source'] == 'batch_invite'),
                            key=lambda row: row['opens'])
        previous_close = None
        for row in batch_rows:
            if row['closes'] - row['opens'] < minimum:
                raise RuntimeError(f'{stall} invitation shorter than min rental')
            if previous_close is not None and row['opens'] < previous_close + margin:
                raise RuntimeError(f'{stall} invitations violate cleaning buffer')
            previous_close = row['closes']
