"""批量候补邀约的领域契约与登记元数据解析。

一批商贩的每一单除了标准 match-stall 查询字段外，还携带登记次序与
商贩规模/用电优先级。解析对常见字段名做宽容接受，核心排序依据仍是
登记时刻（登记先后）与 ``facts.power_w``（高用电户优先）。
"""

from dataclasses import dataclass
from typing import Any, Mapping

from ..primitives import integer, key

# 邀约处置结论
INVITED = 'INVITED'
INVITED_REASSIGNED = 'INVITED_REASSIGNED'

# 未排上的原因码
NO_ELIGIBLE_STALL = 'NO_ELIGIBLE_STALL'          # 单条查询本身没有可裁决通过的摊
BATCH_CAPACITY_EXHAUSTED = 'BATCH_CAPACITY_EXHAUSTED'  # 候选摊在批内时段容量不足

# 批次策略
POLICY_POWER_FIRST = 'power_priority_registration_tiebreak'
POLICY_FIFO = 'registration_fifo'

_TIER_WEIGHT = {'anchor': 3, 'large': 2, 'medium': 1, 'small': 0, 'unknown': 0}


@dataclass(frozen=True)
class Registration:
    """一条批量登记的排序元数据。"""

    request: str
    registered_at: int
    seq: int
    vendor_name: str | None
    tier: str
    power_w: int
    priority: int | None = None

    @property
    def claim_weight(self) -> int:
        """显式优先级优先；否则以用电功率作为“高用电户”的代理权重。"""
        return self.power_w if self.priority is None else self.priority

    @property
    def tier_weight(self) -> int:
        return _TIER_WEIGHT.get(self.tier, 0)

    def claim_key(self):
        # 高用电/高优先级先占位；同权重按登记先后，再按序号与请求键兜底。
        return (-self.claim_weight, self.registered_at, self.seq, self.request)

    def fifo_key(self):
        return (self.registered_at, self.seq, self.request)


@dataclass(frozen=True)
class Option:
    """某一单在某摊位上的一个可行邀约选项（含批前试排时刻）。"""

    stall: str
    revision: int
    group: str
    label: str
    lr_rank: int
    business_index: int
    slot_from: int
    slot_until: int
    fee: float
    spare_power_w: int
    clean_buffer_minutes: int
    min_hours: int
    row: Mapping[str, Any]
    seller: Any

    @property
    def preference_key(self):
        # 全批统一版内的似然比融合排位优先，业务裁决次序兜底。
        return (self.lr_rank, self.business_index, self.stall)

    @property
    def slot_minutes(self) -> int:
        return (self.slot_until - self.slot_from) // 60


@dataclass
class PreparedOrder:
    index: int
    raw: Mapping[str, Any]
    registration: Registration
    seller: Any
    options: tuple[Option, ...]
    receipt: Mapping[str, Any]

    @property
    def request(self) -> str:
        return self.registration.request


@dataclass
class Assignment:
    order: str
    vendor: str | None
    tier: str
    registered_at: int
    seq: int
    power_w: int
    claim_position: int
    stall: str
    revision: int
    group: str
    label: str
    slot_from: int
    slot_until: int
    fee: float
    recall_rank: int
    disposition: str
    preferred_stall: str | None
    note: str

    def public(self) -> dict[str, Any]:
        return {
            'order': self.order,
            'vendor': self.vendor,
            'tier': self.tier,
            'registered_at': self.registered_at,
            'seq': self.seq,
            'power_w': self.power_w,
            'claim_position': self.claim_position,
            'stall': self.stall,
            'revision': self.revision,
            'group': self.group,
            'label': self.label,
            'slot': {'from': self.slot_from, 'until': self.slot_until,
                     'minutes': (self.slot_until - self.slot_from) // 60},
            'fee': self.fee,
            'recall_rank': self.recall_rank,
            'disposition': self.disposition,
            'preferred_stall': self.preferred_stall,
            'reason': 'MUTUAL_INVITE',
            'note': self.note,
        }


@dataclass
class Unassigned:
    order: str
    vendor: str | None
    tier: str
    registered_at: int
    seq: int
    power_w: int
    reason: str
    candidates: tuple[Mapping[str, Any], ...]
    note: str

    def public(self) -> dict[str, Any]:
        return {
            'order': self.order,
            'vendor': self.vendor,
            'tier': self.tier,
            'registered_at': self.registered_at,
            'seq': self.seq,
            'power_w': self.power_w,
            'reason': self.reason,
            'candidates': [dict(candidate) for candidate in self.candidates],
            'note': self.note,
        }


def first_present(raw: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in raw and raw[name] is not None:
            return raw[name]
    return None


def parse_registration(raw: Mapping[str, Any], *, request: str, index: int,
                       batch_at: int, power_w: int) -> Registration:
    """从批量订单消息中解析登记元数据；缺失时以批次时刻与列表序号兜底。"""
    registered = first_present(raw, 'registered_at', 'registered_at_epoch', 'reg_at',
                                'registered_time', 'registered')
    registered_at = integer(registered, 'registered_at') if registered is not None else batch_at
    sequence = first_present(raw, 'seq', 'sequence', 'registration_seq', 'order_seq', 'index')
    seq = integer(sequence, 'seq', 0, 10_000_000) if sequence is not None else index + 1
    vendor = raw.get('vendor')
    vendor = vendor if isinstance(vendor, Mapping) else {}
    tier = first_present(raw, 'tier', 'scale', 'vendor_tier') or vendor.get('tier') or vendor.get('scale') or 'unknown'
    tier = str(tier)
    vendor_name = first_present(raw, 'vendor_name', 'vendor') if not isinstance(raw.get('vendor'), Mapping) else vendor.get('name')
    if vendor_name is None:
        vendor_name = vendor.get('name')
    priority = first_present(raw, 'priority', 'claim_priority') or vendor.get('priority')
    priority_value = integer(priority, 'priority', -10_000_000, 10_000_000) if priority is not None else None
    return Registration(request=key(request, 'request'), registered_at=registered_at, seq=seq,
                        vendor_name=str(vendor_name) if vendor_name is not None else None,
                        tier=tier, power_w=int(power_w), priority=priority_value)
