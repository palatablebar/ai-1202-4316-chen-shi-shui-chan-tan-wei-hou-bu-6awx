from collections import defaultdict

from .contracts import Listing
from ..primitives import Problem, fingerprint, integer, key, real, text, vector, words


from dataclasses import dataclass

@dataclass(frozen=True)
class StallOpeningsAttributes:
    water: bool
    power_w: int
    stall_fee: float
    seller_accepts: tuple[str, ...]
    clean_buffer: int
    min_hours: int

    @classmethod
    def read(cls, attributes):
        unknown = sorted(set(attributes) - {'water', 'power_w', 'stall_fee', 'seller_accepts', 'clean_buffer', 'min_hours'})
        if unknown:
            raise Problem('UNRECOGNIZED_ATTRIBUTE', unknown[0])
        if 'water' not in attributes:
            raise Problem('ATTRIBUTE_MISSING', 'water')
        if type(attributes['water']) is not bool:
            raise Problem('BOOLEAN_REQUIRED', 'water')
        water = attributes['water']
        if 'power_w' not in attributes:
            raise Problem('ATTRIBUTE_MISSING', 'power_w')
        power_w = integer(attributes['power_w'], 'power_w', 0, 12000)
        if 'stall_fee' not in attributes:
            raise Problem('ATTRIBUTE_MISSING', 'stall_fee')
        stall_fee = real(attributes['stall_fee'], 'stall_fee', 0, 100000)
        if 'seller_accepts' not in attributes:
            raise Problem('ATTRIBUTE_MISSING', 'seller_accepts')
        seller_accepts = words(attributes['seller_accepts'], 'seller_accepts')
        if 'clean_buffer' not in attributes:
            raise Problem('ATTRIBUTE_MISSING', 'clean_buffer')
        clean_buffer = integer(attributes['clean_buffer'], 'clean_buffer', 0, 120)
        if 'min_hours' not in attributes:
            raise Problem('ATTRIBUTE_MISSING', 'min_hours')
        min_hours = integer(attributes['min_hours'], 'min_hours', 1, 24)
        return cls(
            water=water,
            power_w=power_w,
            stall_fee=stall_fee,
            seller_accepts=seller_accepts,
            clean_buffer=clean_buffer,
            min_hours=min_hours,
        )

    def export(self):
        return {
            'water': self.water,
            'power_w': self.power_w,
            'stall_fee': self.stall_fee,
            'seller_accepts': self.seller_accepts,
            'clean_buffer': self.clean_buffer,
            'min_hours': self.min_hours,
        }


def stall_requirements(fields):
    if fields['clean_buffer']*2 >= fields['min_hours']*60 or not fields['seller_accepts']:
        raise Problem('STALL_OPENING_NOT_USABLE')


def validate_fields(fields, schema):
    verified = StallOpeningsAttributes.read(fields).export()
    stall_requirements(verified)
    return verified


def review_rows(stream, policy, market):
    versions = defaultdict(list)
    rejected = []
    for line, raw in enumerate(stream, 1):
        try:
            listing = Listing.read(raw, market)
            row = listing.envelope()
            if not listing.withdraw:
                row['fields'] = validate_fields(listing.fields, policy)
        except Problem as error:
            rejected.append({'line': line, **error.response()})
            continue
        versions[listing.key].append((line, row))
    ordered = []
    for identity, deliveries in sorted(versions.items()):
        ranked = sorted(deliveries, key=lambda record: (-record[1]['revision'], record[0]))
        _, nominated = ranked[0]
        verified_revision = nominated['revision']
        fresh = [(line, edition) for line, edition in ranked if edition['revision'] == verified_revision]
        if all(edition == nominated for _, edition in fresh):
            ordered.append(nominated)
            fresh = fresh[1:]
            for line, duplicate in fresh:
                rejected.append({'line': line, 'error': 'DUPLICATE_INTAKE_VERSION', 'key': identity})
        else:
            for line, disputed in fresh:
                rejected.append({'line': line, 'error': 'INCONSISTENT_INTAKE_VERSION', 'key': identity})
        for line, discarded in ranked:
            if discarded['revision'] != verified_revision:
                rejected.append({'line': line, 'error': 'VERSION_SUPERSEDED_IN_DELIVERY', 'key': identity})
    return ordered, sorted(rejected, key=lambda issue: issue['line'])
