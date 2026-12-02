from collections import defaultdict
from itertools import groupby
from operator import itemgetter

from ..primitives import Problem


def apply_changes(previous, incoming):
    rows, removed, rights = {}, previous.tombstones.copy(), previous.scoped.copy()
    pending = [(ref,0,row) for ref,row in previous.rows.items()]
    pending.extend((row['key'],1,row) for row in incoming)
    edits, duplicates = [], []
    for ref, events in groupby(sorted(pending,key=lambda item:item[:2]),key=itemgetter(0)):
        chain = list(events)
        live = chain[0][2] if chain[0][1] == 0 else None
        kind, next_row = chain[-1][1:]
        if kind == 0:
            rows[ref] = live
            continue
        barrier = removed.get(ref,0)
        highest = max(barrier,live['revision'] if live else 0)
        if next_row['revision'] <= highest:
            if next_row == live or (next_row['withdraw'] and barrier == next_row['revision']):
                duplicates.append(ref)
                if live:
                    rows[ref] = live
                continue
            error = 'STALE_SOURCE_REVISION' if highest > next_row['revision'] else 'EDITION_RECORD_CONFLICT'
            raise Problem(error,ref,409)
        edits.append(ref)
        if next_row['withdraw']:
            removed[ref] = next_row['revision']
            rights.pop(ref,None)
        else:
            rows[ref] = next_row
            rights[ref] = next_row['audience']
    return rows,removed,rights,edits,duplicates


def recover_rows(active, archive):
    reopened = {}
    restrictions = {ref: frozenset(roles) for ref,roles in active.scoped.items()}
    for ref, previous in sorted(archive.rows.items()):
        if active.tombstones.get(ref,0) >= previous['revision']:
            continue
        prior = frozenset(previous['audience'])
        enforced = restrictions.get(ref,prior)
        if 'all' in prior:
            audience = enforced
        elif 'all' in enforced:
            audience = prior
        else:
            audience = prior.intersection(enforced)
        reopened[ref] = dict(previous,audience=sorted(audience))
    return reopened,dict(active.tombstones),dict(active.scoped)


def usable_stall_time(slot):
    minimum_hours = slot['fields']['min_hours'] * 3600
    buffer = slot['fields']['clean_buffer'] * 60
    ready, last = slot['opens']+buffer, slot['closes']-buffer
    return (ready,last) if last-ready >= minimum_hours else None


def summarize_change(before, after):
    advertised = defaultdict(list)
    reduced, unreachable = {}, []
    for stall, occupancy in sorted(after.items()):
        facilities = occupancy['fields']
        usable = usable_stall_time(occupancy)
        if usable is None:
            unreachable.append(stall)
        else:
            for vendor in facilities['seller_accepts']:
                advertised[vendor].append({'stall': stall, 'can_wash': facilities['water'], 'electrical_w': facilities['power_w'],
                                           'ready_after_cleaning': usable[0], 'latest_exit': usable[1]})
        if stall in before:
            original = before[stall]['fields']
            no_longer_accepts = sorted(set(original['seller_accepts'])-set(facilities['seller_accepts']))
            power_drop = max(0, original['power_w']-facilities['power_w'])
            if no_longer_accepts or power_drop or original['water'] and not facilities['water']:
                reduced[stall] = {'discontinued_vendor_types': no_longer_accepts, 'reduced_power_w': power_drop,
                                  'wash_connection_removed': original['water'] and not facilities['water']}
    return {'available_by_vendor_type': dict(advertised), 'tight_cleaning_schedule': unreachable,
            'reduced_stall_services': reduced}
