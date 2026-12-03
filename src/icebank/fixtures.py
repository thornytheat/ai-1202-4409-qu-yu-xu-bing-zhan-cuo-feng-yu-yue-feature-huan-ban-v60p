from pathlib import Path
import copy
import json
from concurrent.futures import ThreadPoolExecutor


ROOT = Path(__file__).resolve().parents[2]


def load_settings(directory=None):
    location = Path(directory) if directory else ROOT/'configs'/'policy.json'
    with location.open(encoding='utf-8') as handle:
        return json.load(handle)


def load_scenario(dirty=False):
    path = ROOT/'sample_data'/('operational_changes.json' if dirty else 'working_register.json')
    with path.open(encoding='utf-8') as handle:
        return json.load(handle)


def stage_initial(desk, plant_roster_data):
    with desk.ledger.transaction(writing=True) as plant_roster_transaction:
        if plant_roster_transaction.edition('catalog').generation:
            return False
        prepared = desk.catalog.stage(plant_roster_transaction, plant_roster_data['catalog'])
        if prepared['rejected']:
            raise ValueError('initial records failed validation')
        desk.catalog.publish(plant_roster_transaction, plant_roster_data['publication'])
        desk.rewrite.update(plant_roster_transaction, plant_roster_data['lexicon'])
        desk.policies.update(plant_roster_transaction, plant_roster_data['policy'])
        desk.features.append(plant_roster_transaction, plant_roster_data['observations'])
        if desk.experiments is not None and 'experiment' in plant_roster_data:
            desk.experiments.update(plant_roster_transaction, plant_roster_data['experiment'])
    return True


def follow_changes(desk, updates):
    staged = desk.manage('stage', updates['catalog'])
    checked = {'feed': staged, 'publication': desk.manage('publish', updates['publication'])}
    for operation, field in [('lexicon','lexicon'), ('restrictions','policy'), ('observations','observations')]:
        checked[field] = desk.manage(operation, updates[field])
    if desk.experiments is not None and 'experiment' in updates:
        checked['experiment'] = desk.manage('experiment', updates['experiment'])
    return checked


def _high_capacity_register():
    """A register with a high-nameplate valley station for the confirmable branch."""
    data = copy.deepcopy(load_scenario())
    data['catalog']['changes'] = [
        {
            'operation': 'upsert', 'sequence': 1, 'identifier': 'shift-valley',
            'title': '蓄冰放冷临近谷电站', 'detail': '临近谷电窗口的班次，铭牌裕量充足。',
            'source': '登记点9', 'district': '中区', 'category': '合同温层乙', 'partner': 'compatible-primer',
            'tags': ['蓄冰放冷', '区域供冷'], 'audience': ['public'],
            'opens': 1780000000, 'closes': 2051193600, 'capacity': 12, 'demand_kw': 120.0,
            'fallback': 150, 'quality': 0.95, 'flags': [],
        },
        {
            'operation': 'upsert', 'sequence': 1, 'identifier': 'shift-peak',
            'title': '蓄冰放冷高峰站', 'detail': '高峰班次，排序中应排在谷电站之后。',
            'source': '登记点10', 'district': '北区', 'category': '合同温层甲', 'partner': 'compatible-primer',
            'tags': ['蓄冰放冷', '区域供冷'], 'audience': ['public'],
            'opens': 1780000000, 'closes': 2051193600, 'capacity': 10, 'demand_kw': 120.0,
            'fallback': 140, 'quality': 0.9, 'flags': ['peak'],
        },
    ]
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


def _confirmable_rollback_demo(desk):
    """Rollback meets an in-flight booking whose added load still fits the old valley shift."""
    from .desk import SupplyDesk

    demo_desk = SupplyDesk(desk.ledger.path.parent / 'demo-confirm.sqlite3', desk.settings,
                           clock=lambda: 1780000800)
    register = _high_capacity_register()
    stage_initial(demo_desk, register)
    inflight = demo_desk.search(register['query'] | {
        'request_id': 'demo-confirm-inflight', 'experiment': 'valley_first',
        'demand_kw': 60.0, 'at': 1780000400}, 'reader')
    demo_desk.manage('experiment', {'expected_generation': 1, 'effective_at': 1780000700,
                                    'name': 'shift_order', 'status': 'rolled_back'})
    verdict = demo_desk.confirm('reader', {
        'confirmation_id': 'demo-trial-conf-good', 'request_id': 'demo-confirm-inflight',
        'item_id': 'shift-valley', 'demand_kw': 100.0, 'at': 1780000800,
        'note': '加报至100kW，旧临近谷电班次仍可确认'})
    return {'receipt_variant': inflight['details']['routing']['variant'],
            'old_order': [line['identifier'] for line in inflight['cooling_schedule']],
            'decision': verdict['decision'], 'confirmable': verdict['confirmable'],
            'reason_codes': verdict['reason_codes'], 'basis': verdict['basis'],
            'trial_state': verdict['trial_state']}


def experiment_lifecycle(desk):
    """Exercise both orderings, retry dedup, rollback, late attribution and confirm adjudication."""
    valley_query = {'request_id': 'demo-trial-valley', 'subject': 'demo-trial-business',
                    'text': '移峰出冷', 'at': 1780000400, 'amount': 1, 'demand_kw': 60.0,
                    'limit': 4, 'experiment': 'valley_first'}
    margin_query = {'request_id': 'demo-trial-margin', 'subject': 'demo-trial-business',
                     'text': '移峰出冷', 'at': 1780000400, 'amount': 1, 'demand_kw': 60.0,
                     'limit': 4, 'experiment': 'margin_first'}
    margin = desk.search(margin_query, 'reader')

    # The valley request is issued by concurrent retries of the same request.
    with ThreadPoolExecutor(max_workers=3) as pool:
        replies = list(pool.map(lambda _: desk.search(valley_query, 'reader'), range(3)))
    valley = replies[0]
    target = valley['cooling_schedule'][0]['identifier']

    rollback = desk.manage('experiment', {'expected_generation': 1, 'effective_at': 1780000700,
                                           'name': 'shift_order', 'status': 'rolled_back'})
    late_fulfillment = desk.fulfillment('reader', {
        'fulfillment_id': 'demo-trial-ful-1', 'request_id': 'demo-trial-valley', 'item_id': target,
        'kind': 'fulfilled', 'happened': 1780000850, 'note': '晚到的谷电班次履约记录'})
    after = desk.search({'request_id': 'demo-trial-after', 'subject': 'demo-trial-business',
                         'text': '移峰出冷', 'at': 1780000800, 'amount': 1, 'demand_kw': 60.0,
                         'limit': 4}, 'reader')
    blocked = desk.confirm('reader', {
        'confirmation_id': 'demo-trial-conf-bad', 'request_id': 'demo-trial-valley',
        'item_id': target, 'demand_kw': 70.0, 'at': 1780000500,
        'note': '在途预约加报负荷至70kW，超出原班次裕量'})

    return {
        'schemes': {
            'valley_first': {'routing': valley['details']['routing'],
                             'order': [line['identifier'] for line in valley['cooling_schedule']]},
            'margin_first': {'routing': margin['details']['routing'],
                             'order': [line['identifier'] for line in margin['cooling_schedule']]},
        },
        'concurrent_retries': {'requests': 3, 'replies_identical': all(reply == valley for reply in replies),
                               'display_rows': desk.experiment_report()['display_total']},
        'rollback': rollback,
        'late_fulfillment_after_rollback': late_fulfillment,
        'new_appointment_after_rollback': {'routing': after['details']['routing'],
                                          'order': [line['identifier'] for line in after['cooling_schedule']]},
        'confirm_added_load_over_capacity': {'decision': blocked['decision'],
                                             'confirmable': blocked['confirmable'],
                                             'reason_codes': blocked['reason_codes'],
                                             'basis': blocked['basis']},
        'confirm_added_load_still_feasible': _confirmable_rollback_demo(desk),
        'report': desk.experiment_report(),
    }


def walkthrough(desk, dirty=False):
    normal = load_scenario()
    if not stage_initial(desk, normal):
        raise ValueError('the walkthrough starts with an empty data file')
    tariff_window = normal['query']
    initial = desk.search(tariff_window, 'reader')
    out = {'initial': initial}
    if dirty:
        updates = load_scenario(True)
        out['changes'] = follow_changes(desk, updates)
        out['current'] = desk.search(updates['query'], 'reader')
        with desk.ledger.transaction() as plant_roster_transaction:
            out['observed_versions'] = {ice_station_name: plant_roster_transaction.edition(ice_station_name).marker for ice_station_name in desk.streams}
    else:
        out['current'] = initial
    if desk.experiments is not None:
        out['experiment_trial'] = experiment_lifecycle(desk)
    return out
