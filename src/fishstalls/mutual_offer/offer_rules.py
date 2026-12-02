from decimal import Decimal

from .contracts import allow, refuse
from ..primitives import Problem


def fit_time(stall, request, occupied):
    data = stall['fields']
    buffer = 60 * max(data['clean_buffer'], request.market_buffer)
    first = max(request.start, stall['opens']+buffer)
    last = min(request.end, stall['closes']-buffer)
    needed = data['min_hours']*3600
    for event in sorted(occupied, key=lambda row:(row['opens'],row['closes'])):
        if first+needed <= event['opens']-buffer:
            break
        if event['closes']+buffer > first:
            first = event['closes']+buffer
    return (first, first+needed) if first+needed <= last else None


def evaluate(hits, seller, frame, states, intent):
    if seller.start >= seller.end or seller.start < frame.at:
        raise Problem('VENDOR_INTERVAL_INVALID')
    invitations, no_fit = [], []
    for hit in hits:
        stall = hit.row
        guide = stall['fields']
        if seller.kind not in guide['seller_accepts'] or (seller.needs_water and not guide['water']):
            no_fit.append(refuse(hit, 'STALL_VENDOR_CONSENT_MISSING'))
            continue
        if guide['power_w'] < seller.power_w or Decimal(str(guide['stall_fee'])) > Decimal(str(seller.budget)):
            no_fit.append(refuse(hit, 'STALL_SERVICE_OR_FEE_MISMATCH'))
            continue
        ledger = states.get(stall['key'])
        turn = fit_time(stall, seller, ledger.reservations if ledger else ())
        if turn is None:
            no_fit.append(refuse(hit, 'ADJACENT_CLEANING_WINDOW_OVERLAP'))
            continue
        invitations.append(allow(hit, 'MUTUAL_INVITE', float(-(turn[0]-seller.start)), usable_from=turn[0],
                                 usable_until=turn[1], stall_fee=guide['stall_fee'], group=stall['group']))
    return sorted(invitations, key=lambda entry: (-entry.value, entry.details['stall_fee'], entry.hit.row['key'])) + no_fit



def market_services(hit, requirements, frame):
    """Power needs and supply carry the same watt unit."""
    listing = hit.row
    row = listing['fields']
    value = row['power_w']-requirements.power_w
    return {
        'spare_power_w': round(value, 6),
        'published_power_w': row['power_w'],
        'listing_revision': listing['revision'],
        'record_opens': listing['opens'],
        'record_closes': listing['closes'],
    }


def verify_need(self):
    if self.start >= self.end:
        raise Problem('VENDOR_INTERVAL_INVALID')



def stall_disposition(requirements, confirmed, excluded):
    review = {
        'desired_open_seconds': requirements.end-requirements.start,
        'requested_fee_cap': requirements.budget,
        'supply_buffer_minutes': requirements.market_buffer,
    }
    effects = {reason:0 for reason in ('ADJACENT_CLEANING_WINDOW_OVERLAP', 'STALL_VENDOR_CONSENT_MISSING')}
    measurements = {}
    for decision in confirmed:
        part = decision.details.get('stall_fee')
        if part is not None:
            measurements[decision.hit.row['key']] = part
    for deferred in excluded:
        restriction = deferred.reason
        if restriction in effects:
            effects[restriction] += 1
    review['dispositions'] = effects
    review['observed_stall_fee'] = measurements
    review['material_checks_complete'] = all(item.hit.row['revision']>0 for item in confirmed)
    return {'mutual_confirmation':review}
