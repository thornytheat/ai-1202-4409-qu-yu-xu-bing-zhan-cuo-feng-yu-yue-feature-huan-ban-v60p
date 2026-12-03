import json

from ..storage import Problem, encoded, fingerprint
from .audit import action_signature, assemble, event_target, occurrences, outcome_view, verified
from .contracts import CoolingOfferAction


class CoolingOfferReceipts:
    def __init__(self, settings):
        self.settings = settings

    def request_key(self, tariff_window):
        # An omitted time stays absent from the retry signature.
        return fingerprint(tariff_window)

    def cached(self, plant_roster_transaction, dispatcher, request_id, digest, editions):
        plant_roster_previous = plant_roster_transaction.receipt(dispatcher, request_id)
        if plant_roster_previous is None:
            return None
        token, dispatch_book_result = plant_roster_previous
        if digest != token:
            raise Problem('request_conflict', 'same request_id with different parameters', 409)
        return verified(dispatch_book_result, editions)

    def retrieve(self, plant_roster_transaction, dispatcher, request_id, editions):
        stored = plant_roster_transaction.receipt(dispatcher, request_id)
        if stored is None:
            raise Problem('receipt_missing', 'no receipt for the current reader', 404)
        return verified(stored[1], editions)

    def write(self, plant_roster_transaction, dispatcher, tariff_window, digest, tariff_window_terms, ice_station_hits, cooling_review, cooling_offer, binding):
        dispatch_book_result = assemble(tariff_window, tariff_window_terms, ice_station_hits, cooling_review, cooling_offer, binding, outcome_view)
        plant_roster_transaction.save_receipt(dispatcher, tariff_window['request_id'], digest, dispatch_book_result)
        return json.loads(encoded(dispatch_book_result))

    def recheck(self, plant_roster_transaction, dispatch_book_result, dispatcher, now, plant_roster, cooling_constraints):
        saved = {line['identifier'] for line in dispatch_book_result['cooling_schedule']}
        if not saved:
            return dispatch_book_result
        generation = dispatch_book_result['binding']['query_editions']['catalog']['generation']
        published, current_entries = plant_roster.at(plant_roster_transaction, now)
        if generation != published['generation'] and not self.settings['citations']:
            current_entries = plant_roster.at(plant_roster_transaction, dispatch_book_result['as_of'])[1]
        targets = tuple(ice_station for ice_station in current_entries if ice_station.station_ref in saved)
        reserved_amps_permitted = cooling_constraints.covers(plant_roster_transaction, dispatcher, targets, now)
        if saved != reserved_amps_permitted:
            raise Problem('eligibility_changed', 'cited or selected entries are no longer available', 409)
        return dispatch_book_result

    def history(self, plant_roster_transaction, dispatcher, subject, at):
        return occurrences(plant_roster_transaction, dispatcher, subject, at, self.settings['event_horizon'], self.settings['actions'],
                           self.settings['shared_history'])

    def feedback(self, plant_roster_transaction, dispatcher, raw, time, editions, recheck):
        action = CoolingOfferAction.read(raw)
        if self.settings['shared_history'] and dispatcher not in self.settings['feedback_authorities']:
            raise Problem('feedback_authority_required', 'shared attendance requires staff', 403)
        if action.kind not in self.settings['actions']:
            raise Problem('unknown_feedback', action.kind)
        signature = action_signature(action)
        plant_roster_previous = plant_roster_transaction.action(dispatcher, action.action_id)
        if plant_roster_previous is not None:
            if json.loads(plant_roster_previous['extra'])['signature'] != signature:
                raise Problem('action_conflict', action.action_id, 409)
            return {'action_id': action.action_id, 'recorded_at': plant_roster_previous['happened'], 'duplicate': True}
        answer = recheck(self.retrieve(plant_roster_transaction, dispatcher, action.request_id, editions))
        if time < answer['as_of']:
            raise Problem('early_feedback', 'feedback cannot precede the decision')
        reserved_amps_target = event_target(answer, action.item_id, action.kind)
        routing = answer['details'].get('routing', {})
        plant_roster_transaction.save_action(dispatcher, action.action_id, action.request_id, reserved_amps_target, action.kind, time,
                       {'signature': signature, 'subject': answer['subject'], 'note': action.note,
                        'variant': routing.get('variant'), 'experiment': routing.get('name')})
        return {'action_id': action.action_id, 'recorded_at': time, 'duplicate': False}
