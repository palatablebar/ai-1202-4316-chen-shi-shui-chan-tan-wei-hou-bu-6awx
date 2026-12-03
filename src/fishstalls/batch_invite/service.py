"""批量候补邀约的编排服务。

在一个事务内固定同一个发布版号（``market_sessions.head`` 只读取一次），
对每一条订单复用既有的 查询理解 -> 似然比多路召回 -> 业务裁决 -> 回执
 流水线；单条错单用 SAVEPOINT 隔离，以独立错误项退回，不影响同批其他
 订单。全部成功订单的完整裁决候选交给 :mod:`planner` 做跨单排位。
"""

from dataclasses import dataclass
from typing import Any, Mapping

from ..vendor_profile import service as language
from ..host_acceptance import service as signals
from ..mutual_offer import service as review
from ..mutual_offer.contracts import VendorProfile
from ..primitives import Problem, RequestFrame, moment, record, vector
from ..standby_invite import service as results
from ..stall_neighborhood import service as finder
from .contracts import PreparedOrder, parse_registration
from .planner import plan_batch


@dataclass
class BatchItem:
    index: int
    request: str
    ok: bool
    receipt: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


@dataclass
class BatchRun:
    batch_id: str
    at: int
    edition: int
    edition_stamp: str
    items: tuple[BatchItem, ...]
    plan: dict[str, Any]

    def work_payload(self) -> dict[str, Any]:
        return {
            'batch': self.batch_id,
            'at': self.at,
            'edition': self.edition,
            'settings_stamp': self.edition_stamp,
            'items': [_item_payload(item) for item in self.items],
            'errors': [item.error for item in self.items if not item.ok],
            'allocation': self.plan,
            'summary': self.plan['summary'],
        }

    def lookup_payload(self) -> dict[str, Any]:
        # 兼容既有 /api/match-stall/batch 的 decisions 列表；错单以错误
        # 信封单独退回，而不是让整批回滚。
        decisions = [item.receipt if item.ok else item.error for item in self.items]
        return {
            'decisions': decisions,
            'edition': self.edition,
            'batch': self.batch_id,
            'allocation': self.plan,
            'errors': [item.error for item in self.items if not item.ok],
            'summary': self.plan['summary'],
        }


def _item_payload(item: BatchItem) -> dict[str, Any]:
    if item.ok:
        return {'index': item.index, 'request': item.request, 'ok': True, 'receipt': item.receipt}
    return {'index': item.index, 'request': item.request, 'ok': False, 'error': item.error}


def _error_envelope(exc: Problem, fallback: str) -> dict[str, Any]:
    envelope = {'request': fallback, 'ok': False, 'error': exc.code}
    if exc.field is not None:
        envelope['field'] = exc.field
    envelope['status'] = exc.status
    return envelope


def _process_one(connection, edition, actor, raw: Mapping[str, Any], index: int, batch_at: int):
    """跑一条订单的完整既有流水线，返回 (BatchItem, PreparedOrder|None)。"""
    fallback = str(raw.get('request') or f'order-{index + 1}') if isinstance(raw, Mapping) else f'order-{index + 1}'
    savepoint = f'fish_batch_order_{index}'
    connection.execute(f'SAVEPOINT {savepoint}')
    try:
        identity = f'{actor.market}:{actor.role}:{actor.name}'
        frame = RequestFrame.read(record(raw, 'query'), actor)
        if frame.follows and actor.name == 'anonymous':
            raise Problem('CONVERSATION_REQUIRES_IDENTITY', status=401)
        incoming = results.previous(connection, identity, frame.follows)
        replayed, payload_stamp = results.guard(connection, identity, frame.request, raw)
        live = signals.snapshot(connection, edition, frame.at)
        terms = language.prepare(frame, edition, incoming)
        retrieval = finder.retrieve(terms, edition, frame, live)
        choices = review.decide(retrieval, live, frame, terms)
        receipt = results.issue(connection, replayed, identity, payload_stamp,
                                 frame, terms, retrieval, choices)
        seller = VendorProfile.read(terms.facts)
        registration = parse_registration(raw, request=frame.request, index=index,
                                          batch_at=batch_at, power_w=seller.power_w)
        lr_rank = {hit.row['key']: rank for rank, hit in enumerate(retrieval.hits)}
        options = []
        for business_index, decision in enumerate(choices.allowed):
            row = decision.hit.row
            details = decision.details
            options.append(_make_option(row, decision, lr_rank.get(row['key'], 10**9),
                                        business_index, seller))
        prepared = PreparedOrder(index=index, raw=raw, registration=registration,
                                 seller=seller, options=tuple(options), receipt=receipt)
        connection.execute(f'RELEASE SAVEPOINT {savepoint}')
        return BatchItem(index=index, request=frame.request, ok=True, receipt=receipt), prepared
    except Problem as exc:
        connection.execute(f'ROLLBACK TO SAVEPOINT {savepoint}')
        connection.execute(f'RELEASE SAVEPOINT {savepoint}')
        envelope = _error_envelope(exc, fallback)
        return BatchItem(index=index, request=fallback, ok=False, error=envelope), None


def _make_option(row, decision, lr_rank, business_index, seller):
    from .contracts import Option

    details = decision.details
    return Option(
        stall=row['key'], revision=row['revision'], group=row.get('group', ''),
        label=row.get('label', ''), lr_rank=lr_rank, business_index=business_index,
        slot_from=int(details['usable_from']), slot_until=int(details['usable_until']),
        fee=float(details['stall_fee']), spare_power_w=int(details.get('spare_power_w', 0) or 0),
        clean_buffer_minutes=int(row['fields']['clean_buffer']),
        min_hours=int(row['fields']['min_hours']), row=row, seller=seller)


def _seed_ledger(connection, edition, batch_at: int):
    """以批次时刻折叠实时事件，取批前已占预约与封禁状态作为台账种子。"""
    live = signals.snapshot(connection, edition, batch_at)
    bookings: dict[str, list[tuple[int, int, str]]] = {}
    blocked: dict[str, bool] = {}
    for stall, signal in live.states.items():
        if signal.blocked:
            blocked[stall] = True
        if signal.reservations:
            bookings[stall] = [(int(item['opens']), int(item['closes']), str(item.get('request', '')))
                                for item in signal.reservations]
    return bookings, blocked


def _persist_invitations(connection, batch_id: str, plan: Mapping[str, Any], batch_at: int, edition):
    """把排出的邀约落成 reservation 事件（可选），复用 M6 的容量/修订校验。"""
    for assignment in plan['assignments']:
        event = {
            'event': f'batch-invite:{batch_id}:{assignment["order"]}:{assignment["stall"]}',
            'target': assignment['stall'],
            'revision': assignment['revision'],
            'kind': 'reservation',
            'at': batch_at,
            'data': {'opens': assignment['slot']['from'], 'closes': assignment['slot']['until'],
                     'request': assignment['order']},
        }
        signals.write(connection, event, edition)


def run_batch(connection, edition, actor, message: Mapping[str, Any], queries: list | None = None) -> BatchRun:
    """执行整批候补邀约。``edition`` 必须是本次事务开头读取的同一版号。"""
    if queries is None:
        raw_queries = message.get('queries', message.get('orders'))
        queries = vector(raw_queries, 'queries', 24)
    else:
        queries = vector(queries, 'queries', 24)
    batch_at = moment(message.get('at'))
    batch_id = str(message.get('batch') or f'batch-{edition.number}-{batch_at}')

    items: list[BatchItem] = []
    prepared: list[PreparedOrder] = []
    for index, raw in enumerate(queries):
        item, order = _process_one(connection, edition, actor, raw, index, batch_at)
        items.append(item)
        if order is not None:
            prepared.append(order)

    seed_bookings, blocked = _seed_ledger(connection, edition, batch_at)
    plan = plan_batch(
        prepared, batch_id=batch_id, at=batch_at,
        edition_number=edition.number, edition_stamp=edition.stamp,
        seed_bookings=seed_bookings, sealed=dict(edition.tombstones), blocked=blocked)
    plan['summary']['errors'] = sum(1 for item in items if not item.ok)

    if message.get('persist_reservations'):
        _persist_invitations(connection, batch_id, plan, batch_at, edition)

    return BatchRun(batch_id=batch_id, at=batch_at, edition=edition.number,
                    edition_stamp=edition.stamp, items=tuple(items), plan=plan)
