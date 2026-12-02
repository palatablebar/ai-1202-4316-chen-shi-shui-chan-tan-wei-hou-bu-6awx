from dataclasses import dataclass, field
from typing import Mapping

from ..primitives import Problem, integer, real, text, words


@dataclass(frozen=True)
class Decision:
    hit: object
    eligible: bool
    reason: str
    value: float = 0.0
    details: Mapping = field(default_factory=dict)

    def alternatives(self):
        return self.hit.row['key'], self.reason


def allow(hit, reason, value, **evidence):
    return Decision(hit, True, reason, value, evidence)


def refuse(hit, reason, **evidence):
    return Decision(hit, False, reason, 0.0, evidence)


@dataclass(frozen=True)
class VendorProfile:
    kind: str
    needs_water: bool
    power_w: int
    budget: float
    start: int
    end: int
    market_buffer: int

    @classmethod
    def read(cls, values):
        supported = {'budget', 'end', 'kind', 'locale', 'market_buffer', 'needs_water', 'power_w', 'start'}
        unknown = sorted(values.keys() - supported)
        if unknown:
            raise Problem('UNKNOWN_QUERY_FACT', unknown[0])
        needs_water = values.get('needs_water')
        if type(needs_water) is not bool:
            raise Problem('QUERY_BOOLEAN_REQUIRED', 'needs_water')
        parsed = cls(
            kind=text(values.get('kind'), 'kind'),
            needs_water=needs_water,
            power_w=integer(values.get('power_w'), 'power_w'),
            budget=real(values.get('budget'), 'budget'),
            start=integer(values.get('start'), 'start'),
            end=integer(values.get('end'), 'end'),
            market_buffer=integer(values.get('market_buffer'), 'market_buffer', 0, 120),
        )
        return parsed
