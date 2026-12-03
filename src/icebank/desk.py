from dataclasses import replace
from time import time
import json

from .storage import SupplyLedger, Problem, as_object, fingerprint, key, number, whole
from .load_intent.service import LoadIntentRewriter
from .dispatch_windows.service import DispatchWindowsCatalog
from .demand_limits.contracts import DemandLimitsDemand
from .demand_limits.service import DemandLimitsRestrictions
from .plant_discovery.service import PlantDiscoveryFinder
from .capacity_bridge.service import CapacityBridgeObservations, freshness, selection_counts
from .tariff_schedule.service import TariffScheduleDeskDecision
from .cooling_offer.contracts import CoolingOfferBinding
from .cooling_offer.service import CoolingOfferReceipts
from .cooling_offer.confirmation import BookingConfirmation
from .cooling_offer.fulfillment import FulfillmentIntake
from .experiments.service import ExperimentTrial


class SupplyDesk:
    def __init__(self, path, settings, clock=None):
        self.clock = clock or (lambda: int(time()))
        self.settings = settings
        self.ledger = SupplyLedger(path)
        self.rewrite = LoadIntentRewriter()
        self.catalog = DispatchWindowsCatalog()
        self.policies = DemandLimitsRestrictions(settings)
        self.finder = PlantDiscoveryFinder(settings)
        self.features = CapacityBridgeObservations(settings)
        self.decider = TariffScheduleDeskDecision(settings)
        self.receipts = CoolingOfferReceipts(settings)
        self.experiments = ExperimentTrial(settings)
        # Descriptive aliases for callers that name the trial by its feature.
        self.trial = self.experiments
        self.confirmations = BookingConfirmation(settings)
        self.fulfillments = FulfillmentIntake()
        self.commands = {'stage': self.catalog.stage, 'publish': self.catalog.publish, 'restore': self.catalog.restore,
                         'lexicon': self.rewrite.update, 'restrictions': self.policies.update,
                         'observations': self.features.append, 'experiment': self.experiments.update}
        self.streams = ['catalog', 'lexicon', 'restrictions', 'observations', 'experiments']

    def manage(self, action, cooling_offer_form):
        cooling_endpoint = self.commands.get(action)
        if cooling_endpoint is None:
            raise Problem('operation_missing', action, 404)
        with self.ledger.transaction(writing=True) as plant_roster_transaction:
            return cooling_endpoint(plant_roster_transaction, as_object(cooling_offer_form, 'administrative document'))

    def editions(self):
        with self.ledger.transaction() as plant_roster_transaction:
            now = self.clock()
            return {ice_station_name: {'active': plant_roster_transaction.edition(ice_station_name, at=now).marker, 'head': plant_roster_transaction.edition(ice_station_name).marker}
                    for ice_station_name in self.streams}

    def _live(self, plant_roster_transaction, now):
        live = {ice_station_name: plant_roster_transaction.edition(ice_station_name, at=now).marker for ice_station_name in self.streams}
        return live | {'settings': fingerprint(self.settings)}

    def _attach_confirmation(self, plant_roster_transaction, dispatcher, receipt_view):
        latest = plant_roster_transaction.latest_confirmation(dispatcher, receipt_view['request_id'])
        if latest is not None:
            receipt_view['confirmation'] = json.loads(latest['view'])
        fulfillment_rows = plant_roster_transaction.sql.execute(
            'SELECT fulfillment_id, item_id, kind, happened, received_at, experiment, variant '
            'FROM fulfillments WHERE principal=? AND request_id=? ORDER BY received_at, rowid',
            (dispatcher, receipt_view['request_id'])).fetchall()
        if fulfillment_rows:
            receipt_view['fulfillments'] = [dict(row) for row in fulfillment_rows]
        return receipt_view

    def _request(self, cooling_offer_form, now):
        plant_roster_data = as_object(cooling_offer_form, 'query')
        reserved_amps_permitted = {'text', 'scope', 'request_id', 'subject', 'at', 'amount', 'limit', 'district', 'category',
                   'demand_kw', 'from_request', 'experiment'}
        unknown = sorted(plant_roster_data.keys() - reserved_amps_permitted)
        if unknown:
            raise Problem('unrecognized_query_field', ', '.join(unknown))
        dispatch_book_result = {ice_station_name: key(plant_roster_data[ice_station_name], ice_station_name) for ice_station_name in ('scope', 'district', 'category', 'from_request', 'experiment') if ice_station_name in plant_roster_data}
        dispatch_book_result['request_id'] = key(plant_roster_data.get('request_id'), 'request_id')
        dispatch_book_result['subject'] = key(plant_roster_data.get('subject', dispatch_book_result['request_id']), 'subject')
        dispatch_book_result['text'] = key(plant_roster_data.get('text'), 'text', 420)
        dispatch_book_result['limit'] = whole(plant_roster_data.get('limit', 4), 'limit', 1, self.settings['display_limit'])
        dispatch_book_result['amount'] = whole(plant_roster_data.get('amount', 1), 'amount', 1, self.settings['max_request'])
        if 'demand_kw' in plant_roster_data:
            dispatch_book_result['demand_kw'] = number(plant_roster_data['demand_kw'], 'demand_kw')
        if 'at' in plant_roster_data:
            dispatch_book_result['at'] = whole(plant_roster_data['at'], 'at', high=now)
        return dispatch_book_result

    def search(self, cooling_offer_form, dispatcher):
        dispatcher = key(dispatcher, 'actor')
        with self.ledger.transaction(writing=True) as plant_roster_transaction:
            now = self.clock()
            tariff_window = self._request(cooling_offer_form, now)
            digest = self.receipts.request_key(tariff_window)
            tariff_window.setdefault('at', now)
            live = self._live(plant_roster_transaction, now)
            existing = self.receipts.cached(plant_roster_transaction, dispatcher, tariff_window['request_id'], digest, live)
            if existing is not None:
                repeated = self.receipts.recheck(plant_roster_transaction, existing, dispatcher, now, self.catalog, self.policies)
                return self._attach_confirmation(plant_roster_transaction, dispatcher, repeated)
            return self.execute(plant_roster_transaction, dispatcher, tariff_window, now, live, digest)

    def candidates_at(self, plant_roster_transaction, tariff_window_demand, as_of, now):
        plant_roster_version, ice_station_entries = self.catalog.at(plant_roster_transaction, as_of)
        if as_of != now:
            # Grant history is usable only when the principal still has access.
            permitted = self.policies.covers(plant_roster_transaction, tariff_window_demand.actor, ice_station_entries, now)
            ice_station_entries = tuple(item for item in ice_station_entries if item.station_ref in permitted)
            if self.settings['citations']:
                compressor_current = {item.station_ref: item for item in self.catalog.at(plant_roster_transaction, now)[1]}
                ice_station_entries = tuple(item for item in ice_station_entries if compressor_current.get(item.station_ref) == item)
        return plant_roster_version, ice_station_entries

    def execute(self, journal, dispatcher, form, received, live, fingerprint_):
        expected = form['at']
        parties = DemandLimitsDemand.read(form,dispatcher)
        past = ()
        source = form.get('from_request')
        if source:
            prior = self.receipts.retrieve(journal,dispatcher,source,live)
            self.receipts.recheck(journal,prior,dispatcher,received,self.catalog,self.policies)
            if expected < prior['as_of'] or prior['subject'] != form['subject']:
                raise Problem('invalid_conversation','prior result is outside the current question',409)
            past = prior['context_terms']
        plant_roster, circuit_records = self.candidates_at(journal,parties,expected,received)
        parameters = self.rewrite.prepare(journal,form,expected,past)
        accepted = self.policies.apply(journal,circuit_records,parameters,parties,expected)
        paths = {'catalog':plant_roster,'restrictions':accepted.edition,'lexicon':parameters.edition}
        discovered = self.finder.search(parameters,accepted.accepted,paths)
        index = {element.station_ref:element for element in accepted.accepted}
        possible = tuple(index[hit.station_ref] for hit in discovered.matches)
        epoch, wattage_features = self.features.at(journal,possible,expected)
        versions = paths | {'observations':epoch}
        report = self.decide_live(journal, parties, form, live, versions, received, parameters, discovered, possible, wattage_features)
        chain = CoolingOfferBinding(versions,live,discovered.context_key)
        return self.receipts.write(journal,dispatcher,form,fingerprint_,parameters,discovered,accepted,report,chain)

    def decide_live(self, plant_roster_transaction, tariff_window_demand, tariff_window, live, revisions, now, words, recall, ice_station_entries, values):
        when = tariff_window['at']
        load_slot_events = self.receipts.history(plant_roster_transaction, tariff_window_demand.actor, tariff_window['subject'], when)
        trial = self.experiments
        control = trial.assignment(plant_roster_transaction, tariff_window, tariff_window_demand, when, now) if trial else None
        picked = self.decider.choose(ice_station_entries,recall.matches,values,words,tariff_window_demand,tariff_window,when,load_slot_events,control)
        if trial and picked.lines:
            revisions['experiments'] = live['experiments']
            trial.log_display(plant_roster_transaction,control,picked.details['routing'],now)
        picked.details['signal_summary'] = selection_counts(values)
        picked.details['signal_freshness'] = freshness(values,self.settings['feature_ttl'])
        return picked

    def receipt(self, dispatcher, request_id):
        with self.ledger.transaction() as plant_roster_transaction:
            now = self.clock()
            dispatch_book_result = self.receipts.retrieve(plant_roster_transaction, dispatcher, key(request_id, 'request_id'), self._live(plant_roster_transaction, now))
            checked = self.receipts.recheck(plant_roster_transaction, dispatch_book_result, dispatcher, now, self.catalog, self.policies)
            return self._attach_confirmation(plant_roster_transaction, dispatcher, checked)

    def confirmation_view(self, dispatcher, request_id):
        """Read the latest confirmability basis left on an in-flight receipt.

        This is an operational read of the audit record and deliberately does
        not run the upstream edition gate: a rollback must not erase the basis
        for a decision already made under the original scheme.
        """
        dispatcher = key(dispatcher, 'actor')
        request_id = key(request_id, 'request_id')
        with self.ledger.transaction() as plant_roster_transaction:
            latest = plant_roster_transaction.latest_confirmation(dispatcher, request_id)
            if latest is None:
                raise Problem('confirmation_missing', 'no confirmation basis for this receipt', 404)
            return json.loads(latest['view'])

    def confirm(self, dispatcher, cooling_offer_form):
        """Judge whether an old recommendation still holds after amended load."""
        dispatcher = key(dispatcher, 'actor')
        with self.ledger.transaction(writing=True) as plant_roster_transaction:
            now = self.clock()
            return self.confirmations.adjudicate(plant_roster_transaction, dispatcher,
                                                cooling_offer_form, now, self.catalog,
                                                self.policies, self.experiments)

    # Alias matching the business wording.
    confirm_recommendation = confirm

    def fulfillment(self, dispatcher, cooling_offer_form):
        """Record a (possibly late) fulfillment event attributed to the receipt scheme."""
        dispatcher = key(dispatcher, 'actor')
        with self.ledger.transaction(writing=True) as plant_roster_transaction:
            now = self.clock()
            return self.fulfillments.record(plant_roster_transaction, dispatcher, cooling_offer_form, now)

    record_fulfillment = fulfillment

    def experiment_report(self):
        with self.ledger.transaction() as plant_roster_transaction:
            return self.experiments.report(plant_roster_transaction, self.clock())

    trial_report = experiment_report

    def feedback(self, dispatcher, cooling_offer_form):
        with self.ledger.transaction(writing=True) as plant_roster_transaction:
            now = self.clock()
            return self.receipts.feedback(plant_roster_transaction, dispatcher, cooling_offer_form, now, self._live(plant_roster_transaction, now),
                                          lambda dispatch_book_result: self.receipts.recheck(plant_roster_transaction, dispatch_book_result, dispatcher, now, self.catalog, self.policies))
