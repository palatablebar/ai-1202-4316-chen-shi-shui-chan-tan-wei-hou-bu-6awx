from collections import Counter

from .present import render
from ..primitives import Problem, decode, fingerprint, stable


def stored(connection, owner, request):
    trace = connection.execute('''SELECT edition,signal_head,question,input_stamp,response FROM served_requests
        WHERE owner=:owner AND request_id=:request''',{'owner':owner,'request':request}).fetchone()
    if trace:
        out = dict(trace)
        out['result'] = decode(out.pop('response'))
        return out
    return None


def guard(connection, owner, request, message):
    current = fingerprint(message)
    note = stored(connection,owner,request)
    if not note or note['input_stamp'] == current:
        return note,current
    raise Problem('REQUEST_ID_CONFLICT','request',409)


def issue(connection, original, owner, stamp, frame, terms, retrieval, policy):
    response = render(frame,terms,retrieval,policy).summary()
    response_text = stable(response)
    if original is None:
        connection.execute('''INSERT INTO served_requests(owner,request_id,input_stamp,edition,signal_head,question,response)
            VALUES (?,?,?,?,?,?,?)''',(owner,frame.request,stamp,policy.edition,policy.signal_head,terms.original,response_text))
    elif response_text != stable(original['result']):
        connection.execute('UPDATE served_requests SET edition=?,signal_head=?,question=?,response=? WHERE owner=? AND request_id=?',
                           (terms.edition,policy.signal_head,terms.original,response_text,owner,frame.request))
    return response


def previous(connection, actor, follows):
    if follows:
        entry = connection.execute('SELECT question,edition FROM served_requests WHERE request_id=? AND owner=?',(follows,actor)).fetchone()
        if entry:
            return dict(entry)
    return None


def reconcile(connection, capacity=150):
    recent = connection.execute("SELECT response FROM served_requests ORDER BY rowid DESC LIMIT ?",(capacity,))
    receipts = tuple(decode(row[0]) for row in recent)
    reasons = Counter()
    for receipt in receipts:
        counts = receipt['metrics']
        if counts['considered'] != counts['eligible'] + counts['withheld']:
            raise RuntimeError('stored disposition does not reconcile')
        reasons.update(receipt['filters'])
    return {'recent_receipts':len(receipts),'outcomes':dict(Counter(r['status'] for r in receipts)),
            'by_edition':dict(Counter(str(r['edition']) for r in receipts)),
            'observed_signal_head':max((r['signal_head'] for r in receipts),default=0),
            'uncovered':sum(not r['metrics']['query_coverage'] for r in receipts),
            'reason_totals':dict(reasons),'seller_invites':inspect_stall_access(receipts)}


def inspect_stall_access(invites):
    from decimal import Decimal

    earliest_turns = {}
    vendor_costs = {}
    window_conflicts = 0
    for shortlist in invites:
        window_conflicts += shortlist['filters'].get('ADJACENT_CLEANING_WINDOW_OVERLAP', 0)
        for offer in shortlist['rows']:
            schedule = offer['details']
            stall = offer['key']
            window = (schedule['usable_from'], schedule['usable_until'])
            if stall not in earliest_turns or window < earliest_turns[stall]:
                earliest_turns[stall] = window
            costs = vendor_costs.setdefault(schedule['group'],set())
            costs.add(Decimal(str(schedule['stall_fee'])))
    ladders = {group:[str(fee) for fee in sorted(fees)] for group,fees in sorted(vendor_costs.items())}
    first_offered = [{'stall':stall,'opens':turn[0],'closes':turn[1]} for stall,turn in sorted(earliest_turns.items())]
    return {'fee_ladders_by_market_section': ladders, 'first_offered_turns': first_offered,
            'cleaning_conflict_rejections': window_conflicts, 'times_by_stall': measure_service_turns(invites)}


def measure_service_turns(shortlists):
    offered_times = {}
    for selection in shortlists:
        for decision in selection['rows']:
            estimate = decision['details']
            stall = decision['key']
            elapsed = (estimate['usable_until']-estimate['usable_from'])//60
            time_set = offered_times.setdefault(stall,{'shortest_slot_minutes':elapsed,'slot_starts':set(),'minimum_surplus_w':estimate['spare_power_w']})
            time_set['shortest_slot_minutes'] = min(time_set['shortest_slot_minutes'],elapsed)
            time_set['slot_starts'].add(estimate['usable_from'])
            time_set['minimum_surplus_w'] = min(time_set['minimum_surplus_w'],estimate['spare_power_w'])
    return [{'stall':key,**schedule,'slot_starts':sorted(schedule['slot_starts'])} for key,schedule in sorted(offered_times.items())]
