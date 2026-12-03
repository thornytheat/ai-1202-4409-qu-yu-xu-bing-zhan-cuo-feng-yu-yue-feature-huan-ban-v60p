"""两种班次排序试行、回执归属、并发去重、回退与在途负荷加报裁决的回归用例。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from icebank.desk import SupplyDesk
from icebank.fixtures import load_scenario, load_settings, stage_initial
from icebank.server import ROOT_ROUTE, Service
from icebank.storage import Problem


@contextmanager
def running(desk):
    with Service(('127.0.0.1', 0), desk, 'terminal-operator', {'staff': 'staff-roster-demo'}) as service:
        thread = Thread(target=service.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield 'http://127.0.0.1:' + str(service.server_port)
        finally:
            service.shutdown()
            thread.join(timeout=2)


def ask(site, route, body=None, token=None, method=None):
    headers = {'Content-Type': 'application/json'}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    data = json.dumps(body).encode() if body is not None else None
    request = Request(site + route, data=data, headers=headers, method=method or ('POST' if body is not None else 'GET'))
    try:
        with urlopen(request, timeout=8) as result:
            return result.status, json.load(result)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


def valley_station():
    return {
        'operation': 'upsert', 'sequence': 1, 'identifier': 'shift-valley',
        'title': '蓄冰放冷临近谷电站', 'detail': '临近谷电窗口的班次，铭牌裕量充足。',
        'source': '登记点9', 'district': '中区', 'category': '合同温层乙', 'partner': 'compatible-primer',
        'tags': ['蓄冰放冷', '区域供冷'], 'audience': ['public'],
        'opens': 1780000000, 'closes': 2051193600, 'capacity': 12, 'demand_kw': 120.0,
        'fallback': 150, 'quality': 0.95, 'flags': [],
    }


def peak_station():
    return {
        'operation': 'upsert', 'sequence': 1, 'identifier': 'shift-peak',
        'title': '蓄冰放冷高峰站', 'detail': '高峰班次，排序中应排在谷电站之后。',
        'source': '登记点10', 'district': '北区', 'category': '合同温层甲', 'partner': 'compatible-primer',
        'tags': ['蓄冰放冷', '区域供冷'], 'audience': ['public'],
        'opens': 1780000000, 'closes': 2051193600, 'capacity': 10, 'demand_kw': 120.0,
        'fallback': 140, 'quality': 0.9, 'flags': ['peak'],
    }


def custom_register():
    data = copy.deepcopy(load_scenario())
    data['catalog']['changes'] = [valley_station(), peak_station()]
    data['observations']['rows'] = [
        {'identifier': 'shift-valley', 'field': 'surplus_kw', 'sampled': 1780000240,
         'received': 1780000265, 'schema': 2, 'unit': 'kW', 'value': 150.0, 'origin': 'registered'},
        {'identifier': 'shift-peak', 'field': 'surplus_kw', 'sampled': 1780000240,
         'received': 1780000265, 'schema': 2, 'unit': 'kW', 'value': 140.0, 'origin': 'registered'},
    ]
    data['experiment'] = {
        'expected_generation': 0, 'effective_at': 1780000000, 'name': 'shift_order',
        'status': 'active', 'assignment': 'hash',
        'variants': [
            {'name': 'valley_first', 'order': 'valley_first', 'label': '临近谷电班次排序', 'weight': 50, 'active': True},
            {'name': 'margin_first', 'order': 'margin_first', 'label': '富余裕量优先排序', 'weight': 50, 'active': True},
        ],
        'fallback_order': 'valley_first',
    }
    return data


class TestShiftOrderTrial(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'trial.sqlite3'
        self.settings = load_settings()
        self.sample = load_scenario()
        self.now = self.sample['query']['at']
        self.desk = SupplyDesk(self.path, self.settings, clock=lambda: self.now)
        self.assertTrue(stage_initial(self.desk, self.sample))

    def query(self, request_id, **overrides):
        return self.sample['query'] | {'request_id': request_id} | overrides

    def test_two_schemes_order_shifts_differently_and_receipt_records_adopted_scheme(self):
        valley = self.desk.search(self.query('scheme-valley', experiment='valley_first'), 'reader')
        margin = self.desk.search(self.query('scheme-margin', experiment='margin_first'), 'reader')

        self.assertEqual([line['identifier'] for line in valley['cooling_schedule']],
                         ['supply-central', 'supply-north', 'supply-west'])
        self.assertEqual([line['identifier'] for line in margin['cooling_schedule']],
                         ['supply-west', 'supply-north', 'supply-central'])

        routing = valley['details']['routing']
        self.assertEqual(routing['name'], 'shift_order')
        self.assertEqual(routing['variant'], 'valley_first')
        self.assertEqual(routing['order'], 'valley_first')
        self.assertEqual(routing['basis'], 'request_override')
        self.assertEqual(margin['details']['routing']['variant'], 'margin_first')
        self.assertEqual(margin['details']['routing']['order'], 'margin_first')

        # The adopted scheme is durable on the stored receipt and survives reopen.
        reopened = SupplyDesk(self.path, self.settings, clock=lambda: self.now)
        stored = reopened.receipt('reader', 'scheme-valley')
        self.assertEqual(stored['details']['routing']['variant'], 'valley_first')

    def test_hash_assignment_is_stable_per_request(self):
        first = self.desk.search(self.query('bucketed-request'), 'reader')
        reopened = SupplyDesk(self.path, self.settings, clock=lambda: self.now)
        second = reopened.search(self.query('bucketed-request'), 'reader')
        self.assertEqual(first['details']['routing']['variant'], second['details']['routing']['variant'])
        self.assertIn(first['details']['routing']['variant'], ('valley_first', 'margin_first'))
        self.assertEqual(first['details']['routing']['basis'], 'hash_assignment')

        # Weighted bucketing honours a single active weight.
        with self.desk.ledger.transaction() as tx:
            doc = self.desk.experiments.default_document
            spec = type(doc.variants[0])(name='only', order='valley_first', label='only', weight=100, active=True)
            control = self.desk.experiments._control(
                {'request_id': 'any', 'actor': 'reader'}, spec.name, spec.order, 'test',
                active=True, document=type(doc)(doc.name, 'active', 'hash', (spec,), 'valley_first'))
            chosen, _ = self.desk.experiments._weighted_choice('any', (spec,))
            self.assertEqual(chosen.name, 'only')
            self.assertEqual(control['variant'], 'only')

    def test_concurrent_retries_of_one_request_count_display_once(self):
        body = self.query('concurrent-display', experiment='valley_first')
        with running(self.desk) as site, ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda _: ask(site, ROOT_ROUTE, body), range(4)))
        self.assertTrue(all(status == 200 for status, _ in replies), replies)
        self.assertEqual(replies[0][1], replies[-1][1])

        with self.desk.ledger.transaction() as tx:
            self.assertEqual(tx.sql.execute(
                "SELECT COUNT(*) FROM receipts WHERE request_id='concurrent-display'").fetchone()[0], 1)
            self.assertEqual(tx.sql.execute(
                "SELECT COUNT(*) FROM experiment_displays WHERE request_id='concurrent-display'").fetchone()[0], 1)

        report = self.desk.experiment_report()
        valley = next(variant for variant in report['variants'] if variant['name'] == 'valley_first')
        self.assertEqual(valley['display_count'], 1)
        self.assertEqual(valley['display_requests'], ['concurrent-display'])
        self.assertEqual(report['display_total'], sum(v['display_count'] for v in report['variants'])
                         + report['baseline']['display_count'])

        # Replaying the display hook itself is idempotent.
        receipt = self.desk.search(body, 'reader')
        routing = receipt['details']['routing']
        with self.desk.ledger.transaction(writing=True) as tx:
            first = self.desk.experiments.log_display(
                tx, {'name': 'shift_order', 'actor': 'reader', 'request_id': 'hook-key',
                     'variant': 'valley_first', 'order': 'valley_first'}, routing, self.now)
            second = self.desk.experiments.log_display(
                tx, {'name': 'shift_order', 'actor': 'reader', 'request_id': 'hook-key',
                     'variant': 'valley_first', 'order': 'valley_first'}, routing, self.now)
        self.assertTrue(first['recorded'])
        self.assertFalse(second['recorded'])
        self.assertTrue(second['deduped'])

    def test_rollback_withdraws_scheme_for_new_appointments_but_keeps_old_attribution(self):
        old_query = self.query('before-rollback', experiment='valley_first')
        old = self.desk.search(old_query, 'reader')
        self.assertEqual(old['details']['routing']['variant'], 'valley_first')
        self.assertEqual(old['cooling_schedule'][0]['identifier'], 'supply-central')

        self.now = 1780000700
        rollback = self.desk.manage('experiment', {
            'expected_generation': 1, 'effective_at': 1780000700,
            'name': 'shift_order', 'status': 'rolled_back'})
        self.assertEqual(rollback['edition']['generation'], 2)
        self.assertEqual(self.desk.editions()['experiments']['active']['generation'], 2)

        self.now = 1780000800
        after = self.desk.search(self.query('after-rollback', at=1780000800), 'reader')
        routing = after['details']['routing']
        self.assertEqual(routing['variant'], 'baseline')
        self.assertFalse(routing['active'])
        self.assertEqual(routing['basis'], 'experiment_rolled_back')
        # The restored production ordering still surfaces the near valley shift first.
        self.assertEqual(after['cooling_schedule'][0]['identifier'], 'supply-central')

        # An explicit request for the withdrawn pilot scheme cannot revive it.
        forced = self.desk.search(self.query('after-forced', at=1780000800, experiment='margin_first'), 'reader')
        self.assertEqual(forced['details']['routing']['variant'], 'baseline')
        self.assertNotEqual(forced['cooling_schedule'][0]['identifier'], 'supply-west')

        # The historical receipt keeps the scheme it was actually issued under.
        self.assertEqual(old['details']['routing']['variant'], 'valley_first')
        with self.assertRaises(Problem) as stale:
            self.desk.search(old_query, 'reader')
        self.assertEqual(stale.exception.code, 'edition_changed')

    def test_late_fulfillment_after_rollback_still_counts_original_scheme(self):
        old = self.desk.search(self.query('late-ful', experiment='valley_first'), 'reader')
        target = old['cooling_schedule'][0]['identifier']
        self.assertEqual(target, 'supply-central')

        self.now = 1780000700
        self.desk.manage('experiment', {'expected_generation': 1, 'effective_at': 1780000700,
                                        'status': 'rolled_back'})
        self.now = 1780000900

        late = self.desk.fulfillment('reader', {
            'fulfillment_id': 'ful-late-1', 'request_id': 'late-ful', 'item_id': target,
            'kind': 'fulfilled', 'happened': 1780000850, 'note': '班次实际履约，记录晚到'})
        self.assertFalse(late['duplicate'])
        self.assertEqual(late['attribution'],
                         {'experiment': 'shift_order', 'variant': 'valley_first', 'order': 'valley_first'})

        # Safe retry of the same fulfillment record.
        again = self.desk.fulfillment('reader', {
            'fulfillment_id': 'ful-late-1', 'request_id': 'late-ful', 'item_id': target,
            'kind': 'fulfilled', 'happened': 1780000850, 'note': '班次实际履约，记录晚到'})
        self.assertTrue(again['duplicate'])
        with self.assertRaises(Problem) as conflict:
            self.desk.fulfillment('reader', {
                'fulfillment_id': 'ful-late-1', 'request_id': 'late-ful', 'item_id': target,
                'kind': 'fulfilled', 'happened': 1780000850, 'note': 'different note'})
        self.assertEqual(conflict.exception.code, 'fulfillment_conflict')

        # A post-rollback receipt is attributed to baseline.
        after = self.desk.search(self.query('baseline-ful', at=1780000900), 'reader')
        self.assertEqual(after['details']['routing']['variant'], 'baseline')
        self.desk.fulfillment('reader', {'fulfillment_id': 'ful-base-1', 'request_id': 'baseline-ful',
                                          'item_id': after['cooling_schedule'][0]['identifier'],
                                          'kind': 'completed', 'happened': 1780000950})

        report = self.desk.experiment_report()
        valley = next(v for v in report['variants'] if v['name'] == 'valley_first')
        margin = next(v for v in report['variants'] if v['name'] == 'margin_first')
        self.assertEqual(valley['fulfillment_count'], 1)
        self.assertEqual(valley['fulfillment_ids'], ['ful-late-1'])
        self.assertEqual(margin['fulfillment_count'], 0)
        self.assertEqual(report['baseline']['fulfillment_count'], 1)
        self.assertEqual(report['baseline']['fulfillment_ids'], ['ful-base-1'])

        with self.desk.ledger.transaction() as tx:
            row = tx.fulfillment('reader', 'ful-late-1')
            self.assertEqual(row['variant'], 'valley_first')
            self.assertEqual(row['experiment'], 'shift_order')

        with self.assertRaises(Problem) as missing:
            self.desk.fulfillment('reader', {'fulfillment_id': 'nope', 'request_id': 'does-not-exist'})
        self.assertEqual(missing.exception.code, 'receipt_missing')
        with self.assertRaises(Problem) as foreign_item:
            self.desk.fulfillment('reader', {'fulfillment_id': 'bad-item', 'request_id': 'late-ful',
                                             'item_id': 'supply-new'})
        self.assertEqual(foreign_item.exception.code, 'item_not_presented')

    def test_confirm_infeasible_added_load_leaves_numeric_basis_in_receipt(self):
        receipt = self.desk.search(self.query('confirm-bad', experiment='valley_first', demand_kw=60.0), 'reader')
        self.assertEqual(receipt['cooling_schedule'][0]['identifier'], 'supply-central')

        verdict = self.desk.confirm('reader', {
            'confirmation_id': 'conf-bad-1', 'request_id': 'confirm-bad', 'item_id': 'supply-central',
            'demand_kw': 70.0, 'at': 1780000500, 'note': '在途预约加报 10kW'})
        self.assertEqual(verdict['decision'], 'not_confirmable')
        self.assertFalse(verdict['confirmable'])
        self.assertIn('surplus_insufficient', verdict['reason_codes'])
        self.assertIn('cooling_nameplate_limit', verdict['reason_codes'])
        self.assertEqual(verdict['item_id'], 'supply-central')
        self.assertTrue(verdict['load_increased'])

        line_basis = verdict['basis'][0]
        self.assertEqual(line_basis['identifier'], 'supply-central')
        surplus = next(check for check in line_basis['checks'] if check['code'] == 'surplus_insufficient')
        self.assertFalse(surplus['passed'])
        self.assertEqual(surplus['available_kw'], 66.0)
        self.assertEqual(surplus['required_kw'], 70.0)
        self.assertEqual(surplus['margin_kw'], -4.0)
        nameplate = next(check for check in line_basis['checks'] if check['code'] == 'cooling_nameplate_limit')
        self.assertFalse(nameplate['passed'])
        self.assertEqual(nameplate['available_kw'], 60.0)

        # The basis is readable back from the receipt audit record.
        stored_view = self.desk.confirmation_view('reader', 'confirm-bad')
        self.assertEqual(stored_view['confirmation_id'], 'conf-bad-1')
        self.assertEqual(stored_view['decision'], 'not_confirmable')

        # Idempotent retry; conflicting payload on the same id is rejected.
        retry = self.desk.confirm('reader', {
            'confirmation_id': 'conf-bad-1', 'request_id': 'confirm-bad', 'item_id': 'supply-central',
            'demand_kw': 70.0, 'at': 1780000500, 'note': '在途预约加报 10kW'})
        self.assertTrue(retry['duplicate'])
        self.assertEqual(retry['decision'], 'not_confirmable')
        with self.assertRaises(Problem) as conflict:
            self.desk.confirm('reader', {
                'confirmation_id': 'conf-bad-1', 'request_id': 'confirm-bad', 'item_id': 'supply-central',
                'demand_kw': 71.0, 'at': 1780000500})
        self.assertEqual(conflict.exception.code, 'confirmation_conflict')

    def test_confirm_still_feasible_after_rollback_preserves_old_valley_shift(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        custom_path = Path(folder.name) / 'custom.sqlite3'
        custom_now = 1780000400
        custom = SupplyDesk(custom_path, self.settings, clock=lambda: custom_now)
        self.assertTrue(stage_initial(custom, custom_register()))

        inflight = custom.search(
            custom_register()['query'] | {'request_id': 'inflight-mega', 'experiment': 'valley_first',
                                          'demand_kw': 60.0, 'at': 1780000400}, 'reader')
        self.assertEqual(inflight['cooling_schedule'][0]['identifier'], 'shift-valley')
        self.assertEqual(inflight['details']['routing']['variant'], 'valley_first')

        # Rollback lands while the appointment is in flight.
        custom_now = 1780000700
        custom.manage('experiment', {'expected_generation': 1, 'effective_at': 1780000700,
                                     'status': 'rolled_back'})
        custom_now = 1780000800

        verdict = custom.confirm('reader', {
            'confirmation_id': 'conf-good-1', 'request_id': 'inflight-mega', 'item_id': 'shift-valley',
            'demand_kw': 100.0, 'at': 1780000800, 'note': '加报 40kW 后仍在谷电站裕量内'})
        self.assertEqual(verdict['decision'], 'confirmed')
        self.assertTrue(verdict['confirmable'])
        self.assertEqual(verdict['reason_codes'], [])
        self.assertEqual(verdict['original_scheme']['variant'], 'valley_first')
        self.assertEqual(verdict['trial_state']['status'], 'rolled_back')
        checks = {check['code']: check for check in verdict['basis'][0]['checks']}
        self.assertTrue(checks['surplus_insufficient']['passed'])
        self.assertEqual(checks['surplus_insufficient']['available_kw'], 150.0)
        self.assertEqual(checks['surplus_insufficient']['required_kw'], 100.0)
        self.assertEqual(checks['surplus_insufficient']['margin_kw'], 50.0)
        self.assertTrue(checks['cooling_nameplate_limit']['passed'])
        self.assertTrue(checks['window_half_open']['passed'])
        self.assertTrue(checks['restriction_clear']['passed'])
        self.assertTrue(checks['audience_authorized']['passed'])

        # Beyond the measured surplus the old suggestion must not be confirmed.
        stretched = custom.confirm('reader', {'request_id': 'inflight-mega', 'item_id': 'shift-valley',
                                             'demand_kw': 160.0, 'at': 1780000800})
        self.assertEqual(stretched['decision'], 'not_confirmable')
        self.assertIn('surplus_insufficient', stretched['reason_codes'])

        with self.assertRaises(Problem) as missing:
            custom.confirm('reader', {'request_id': 'ghost', 'demand_kw': 1.0})
        self.assertEqual(missing.exception.code, 'receipt_missing')
        with self.assertRaises(Problem) as foreign:
            custom.confirm('other-reader', {'request_id': 'inflight-mega', 'demand_kw': 1.0})
        self.assertEqual(foreign.exception.code, 'receipt_missing')

    def test_http_surface_covers_report_confirm_fulfillment_and_admin_gate(self):
        receipt = self.desk.search(self.query('http-case', experiment='valley_first'), 'reader')
        target = receipt['cooling_schedule'][0]['identifier']
        with running(self.desk) as site:
            status, routes = ask(site, '/routes')
            self.assertEqual(status, 200)
            for fragment in ('POST /api/supply/confirm', 'POST /api/supply/fulfillment',
                             'GET /api/supply/experiment/report', 'GET /api/admin/experiment/report'):
                self.assertIn(fragment, routes['routes'])

            status, report = ask(site, ROOT_ROUTE + '/experiment/report')
            self.assertEqual(status, 200)
            self.assertEqual(report['experiment'], 'shift_order')

            status, verdict = ask(site, ROOT_ROUTE + '/confirm', {
                'confirmation_id': 'http-conf-1', 'request_id': 'http-case', 'item_id': target,
                'demand_kw': 60.0, 'at': self.now})
            self.assertEqual(status, 200, verdict)
            self.assertEqual(verdict['decision'], 'confirmed')

            status, readback = ask(site, ROOT_ROUTE + '/confirmation?request_id=http-case')
            self.assertEqual(status, 200, readback)
            self.assertEqual(readback['confirmation_id'], 'http-conf-1')

            status, done = ask(site, ROOT_ROUTE + '/fulfillment', {
                'fulfillment_id': 'http-ful-1', 'request_id': 'http-case', 'item_id': target,
                'kind': 'fulfilled'})
            self.assertEqual(status, 200, done)
            self.assertEqual(done['attribution']['variant'], 'valley_first')

            status, _ = ask(site, '/api/admin/experiment', {'expected_generation': 1,
                            'effective_at': 1780000700, 'status': 'rolled_back'})
            self.assertEqual(status, 401)
            status, published = ask(site, '/api/admin/experiment', {
                'expected_generation': 1, 'effective_at': 1780000700, 'status': 'rolled_back'},
                token='terminal-operator')
            self.assertEqual(status, 200, published)
            self.assertEqual(published['status'], 'rolled_back')
            self.now = 1780000800
            status, admin_report = ask(site, '/api/admin/experiment/report', token='terminal-operator')
            self.assertEqual(status, 200)
            self.assertEqual(admin_report['status'], 'rolled_back')
            status, _ = ask(site, '/api/admin/experiment/report')
            self.assertEqual(status, 401)

    def test_feedback_actions_are_attributed_to_receipt_scheme_and_visible_on_receipt(self):
        receipt = self.desk.search(self.query('feedback-trace', experiment='valley_first'), 'reader')
        target = receipt['cooling_schedule'][0]['identifier']
        accepted = self.desk.feedback('reader', {
            'request_id': 'feedback-trace', 'action_id': 'act-1', 'item_id': target,
            'kind': 'acknowledge', 'note': '经理确认该谷电班次'})
        self.assertFalse(accepted['duplicate'])

        # The action row carries the scheme frozen from the receipt routing.
        with self.desk.ledger.transaction() as tx:
            row = tx.action('reader', 'act-1')
            extra = json.loads(row['extra'])
            self.assertEqual(extra['variant'], 'valley_first')
            self.assertEqual(extra['experiment'], 'shift_order')

        report = self.desk.experiment_report()
        valley = next(v for v in report['variants'] if v['name'] == 'valley_first')
        self.assertEqual(valley['feedback_count'], 1)
        self.assertEqual(report['feedback_total'], 1)

        self.desk.fulfillment('reader', {'fulfillment_id': 'trace-ful-1', 'request_id': 'feedback-trace',
                                         'item_id': target, 'kind': 'fulfilled'})
        traced = self.desk.receipt('reader', 'feedback-trace')
        self.assertEqual(traced['details']['routing']['variant'], 'valley_first')
        self.assertEqual([item['fulfillment_id'] for item in traced['fulfillments']], ['trace-ful-1'])

    def test_minimal_experiment_document_falls_back_to_two_builtin_schemes(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        bare = SupplyDesk(Path(folder.name) / 'bare.sqlite3', self.settings, clock=lambda: 1780000400)
        with bare.ledger.transaction(writing=True) as tx:
            updated = bare.experiments.update(tx, {'expected_generation': 0, 'effective_at': 1780000000})
            self.assertEqual(updated['variants'], ['valley_first', 'margin_first'])
            self.assertEqual(updated['active_variants'], ['valley_first', 'margin_first'])
            demand = type('Demand', (), {'actor': 'reader'})()
            form = {'request_id': 'bare-request', 'subject': 's', 'experiment': 'margin_first'}
            control = bare.experiments.assignment(tx, form, demand, 1780000400, 1780000400)
            self.assertEqual(control['variant'], 'margin_first')
            self.assertEqual(control['order'], 'margin_first')

            bare.experiments.update(tx, {'expected_generation': 1, 'effective_at': 1780000700,
                                         'status': 'rolled_back'})
            rolled = bare.experiments.assignment(tx, {'request_id': 'bare-request-2'}, demand,
                                                 1780000800, 1780000800)
            self.assertEqual(rolled['variant'], 'baseline')
            self.assertEqual(rolled['basis'], 'experiment_rolled_back')

    def test_string_variants_and_experiment_name_override_are_tolerated(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        bare = SupplyDesk(Path(folder.name) / 'string-variants.sqlite3', self.settings,
                          clock=lambda: 1780000400)
        with bare.ledger.transaction(writing=True) as tx:
            bare.experiments.update(tx, {'expected_generation': 0, 'effective_at': 1780000000,
                                         'name': 'shift_order',
                                         'variants': ['valley_first', 'margin_first']})
            demand = type('Demand', (), {'actor': 'reader'})()
            named = bare.experiments.assignment(
                tx, {'request_id': 'name-override', 'experiment': 'shift_order'}, demand,
                1780000400, 1780000400)
            self.assertIn(named['variant'], ('valley_first', 'margin_first'))
            self.assertEqual(named['basis'], 'hash_assignment')
            forced = bare.experiments.assignment(
                tx, {'request_id': 'name-override-2', 'experiment': 'margin_first'}, demand,
                1780000400, 1780000400)
            self.assertEqual(forced['variant'], 'margin_first')

    def test_cli_experiment_report_and_load_experiment(self):
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ)
        env['PYTHONPATH'] = str(root / 'src')
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / 'cli.sqlite3')
            seed = subprocess.run([sys.executable, '-m', 'icebank', '--db', db, 'seed'],
                                  capture_output=True, text=True, env=env, timeout=20, cwd=str(root))
            self.assertEqual(seed.returncode, 0, seed.stderr)
            report = subprocess.run([sys.executable, '-m', 'icebank', '--db', db, 'experiment-report'],
                                    capture_output=True, text=True, env=env, timeout=20, cwd=str(root))
            self.assertEqual(report.returncode, 0, report.stderr)
            payload = json.loads(report.stdout)
            self.assertEqual(payload['experiment'], 'shift_order')
            self.assertEqual({v['name'] for v in payload['variants']}, {'valley_first', 'margin_first'})

            rollback_file = Path(folder) / 'rollback.json'
            rollback_file.write_text(json.dumps({'expected_generation': 1, 'effective_at': 1780000700,
                                                 'status': 'rolled_back'}), encoding='utf-8')
            loaded = subprocess.run([sys.executable, '-m', 'icebank', '--db', db, 'load',
                                     'experiment', str(rollback_file)],
                                    capture_output=True, text=True, env=env, timeout=20, cwd=str(root))
            self.assertEqual(loaded.returncode, 0, loaded.stderr)
            self.assertEqual(json.loads(loaded.stdout)['status'], 'rolled_back')


if __name__ == '__main__':
    unittest.main()
