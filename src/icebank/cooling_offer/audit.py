from collections import Counter
from dataclasses import asdict
import json

from ..storage import Problem, fingerprint
from .contracts import CoolingOfferBinding


OUTPUT = 'cooling_schedule'


def assemble(tariff_window, tariff_window_terms, ice_station_hits, cooling_review, cooling_offer, binding, lookup):
    cooling_offer_payload = cooling_offer.describe()
    cooling_offer_issued, visible, state = cooling_offer_payload.pop('items'),cooling_review.accepted,cooling_offer_payload.pop('status')
    constraints = {'eligible_count':len(visible),'rejected':cooling_review.reasons,'binding':binding.describe()}
    readback = {'context_terms':list(dict.fromkeys([*tariff_window_terms.terms,*tariff_window_terms.context_terms])),
                'referenced_receipt':tariff_window.get('from_request') if tariff_window_terms.continuation else None}
    outputs = {'cooling_schedule':cooling_offer_issued,'outcome':state,'details':cooling_offer_payload,'selection':lookup(cooling_offer_issued,tariff_window,cooling_offer_payload)}
    return {**outputs,**constraints,**readback,
            'request_id':tariff_window['request_id'],'subject':tariff_window['subject'],'as_of':tariff_window['at'],
            'query':{'normalized':tariff_window_terms.text,'anchors':tariff_window_terms.anchors,'replacements':tariff_window_terms.replacements},
            'retrieval':{'channels':ice_station_hits.channels,'diagnostics':ice_station_hits.diagnostics,'fallback':ice_station_hits.reason}}


def verified(dispatch_book_result, versions):
    cooling_offer_form = dispatch_book_result['binding']
    holder = CoolingOfferBinding(cooling_offer_form['query_editions'], cooling_offer_form['live_editions'], cooling_offer_form['retrieval_key'])
    outdated = holder.outdated(versions)
    if outdated:
        raise Problem('edition_changed', ', '.join(outdated), 409)
    return dispatch_book_result


def event_target(dispatch_book_result, item, kind):
    if kind == 'zero_results':
        if item or dispatch_book_result[OUTPUT]:
            raise Problem('unexpected_result_feedback', 'zero_results requires an empty result')
        return ''
    if item not in {line['identifier'] for line in dispatch_book_result[OUTPUT]}:
        raise Problem('item_not_presented', 'item is not part of this receipt')
    return dispatch_book_result['details'].get('delivery_keys', {}).get(item, item)


def occurrences(plant_roster_transaction, dispatcher, subject, at, window, kinds, global_events):
    dispatch_book_result = plant_roster_transaction.sql.execute('SELECT kind,item_id,happened FROM actions '
                            'WHERE happened > :floor AND happened <= :ceiling '
                            "AND (:common OR (principal=:principal AND json_extract(extra,'$.subject')=:subject)) "
                            'ORDER BY happened DESC,action_id',
                            dict(floor=max(0,at-window),ceiling=at,common=global_events,principal=dispatcher,subject=subject))
    from itertools import islice

    relevant = (dict(event) for event in dispatch_book_result if event['kind'] in kinds)
    return tuple(islice(relevant,4000))


def action_signature(action):
    return fingerprint(asdict(action))


def pick_totals(picks):
    cooling_offer_chosen = Counter()
    allocated = 0
    for item in picks:
        cooling_offer_chosen[item['source']] += 1
        allocated += item['quantity']
    return cooling_offer_chosen, allocated


def outcome_view(picks, tariff_window, plant_roster_data):
    requested = tariff_window.get('demand_kw') or 0
    return {'kw_margin': {item['identifier']: round(item['signals']['value'] - requested, 6) for item in picks},
            'available_with_fallback': [item['identifier'] for item in picks if item['signals']['reason']]}
