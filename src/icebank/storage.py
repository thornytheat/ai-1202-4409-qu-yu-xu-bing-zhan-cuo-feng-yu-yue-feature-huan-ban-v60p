from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3


class Problem(ValueError):
    def __init__(self, code, load_slot_detail, compressor_status=422):
        super().__init__(load_slot_detail)
        self.code = code
        self.status = compressor_status


def as_object(wattage_value, what):
    if not isinstance(wattage_value, dict):
        raise Problem('object_required', f'{what} must be an object')
    return wattage_value


def key(wattage_value, ice_station_name, bound=120):
    if not isinstance(wattage_value, str) or not wattage_value.strip() or len(wattage_value) > bound:
        raise Problem('invalid_text', f'{ice_station_name} must be a non-empty string of at most {bound} characters')
    return wattage_value.strip()


def whole(wattage_value, ice_station_name, low=0, high=9_007_199_254_740_991):
    if type(wattage_value) is not int or not low <= wattage_value <= high:
        raise Problem('invalid_integer', f'{ice_station_name} must be an integer between {low} and {high}')
    return wattage_value


def number(wattage_value, ice_station_name, minimum=0.0, maximum=1e9):
    if type(wattage_value) not in (float, int) or not minimum <= wattage_value <= maximum:
        raise Problem('invalid_number', f'{ice_station_name} must be a finite number between {minimum} and {maximum}')
    return float(wattage_value)


def many(wattage_value, ice_station_name, bound=3000):
    if not isinstance(wattage_value, list) or len(wattage_value) > bound:
        raise Problem('invalid_list', f'{ice_station_name} must be an array of at most {bound} entries')
    return wattage_value


def encoded(wattage_value):
    return json.dumps(wattage_value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(wattage_value):
    return sha256(encoded(wattage_value).encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class Edition:
    stream: str
    generation: int
    starts: int
    digest: str
    value: object

    @property
    def marker(self):
        return {'generation': self.generation, 'starts': self.starts, 'digest': self.digest}


SCHEMA = '''
CREATE TABLE IF NOT EXISTS edition_content (content_key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS edition_clock (
    name TEXT NOT NULL, serial INTEGER NOT NULL, valid_from INTEGER NOT NULL,
    content_key TEXT NOT NULL REFERENCES edition_content(content_key), PRIMARY KEY(name, serial)
);
CREATE INDEX IF NOT EXISTS clock_as_of ON edition_clock(name, valid_from DESC, serial DESC);
CREATE TABLE IF NOT EXISTS drafts (
    draft_id TEXT PRIMARY KEY, base INTEGER NOT NULL, body TEXT NOT NULL,
    promoted INTEGER
);
CREATE TABLE IF NOT EXISTS receipts (
    principal TEXT NOT NULL, request_id TEXT NOT NULL, request_digest TEXT NOT NULL,
    result TEXT NOT NULL, PRIMARY KEY(principal, request_id)
);
CREATE TABLE IF NOT EXISTS actions (
    principal TEXT NOT NULL, action_id TEXT NOT NULL, request_id TEXT NOT NULL,
    item_id TEXT NOT NULL, kind TEXT NOT NULL, happened INTEGER NOT NULL, extra TEXT NOT NULL,
    PRIMARY KEY(principal, action_id)
);
CREATE INDEX IF NOT EXISTS actions_item ON actions(item_id, kind, happened);
CREATE TABLE IF NOT EXISTS experiment_displays (
    experiment TEXT NOT NULL, principal TEXT NOT NULL, request_id TEXT NOT NULL,
    variant TEXT NOT NULL, ordering TEXT NOT NULL, occurred INTEGER NOT NULL,
    routing TEXT NOT NULL,
    PRIMARY KEY(experiment, principal, request_id)
);
CREATE INDEX IF NOT EXISTS displays_variant ON experiment_displays(experiment, variant);
CREATE TABLE IF NOT EXISTS fulfillments (
    principal TEXT NOT NULL, fulfillment_id TEXT NOT NULL, request_id TEXT NOT NULL,
    item_id TEXT NOT NULL, kind TEXT NOT NULL, happened INTEGER NOT NULL,
    received_at INTEGER NOT NULL, experiment TEXT, variant TEXT, extra TEXT NOT NULL,
    PRIMARY KEY(principal, fulfillment_id)
);
CREATE INDEX IF NOT EXISTS fulfillments_request ON fulfillments(principal, request_id);
CREATE INDEX IF NOT EXISTS fulfillments_variant ON fulfillments(experiment, variant);
CREATE TABLE IF NOT EXISTS confirmations (
    principal TEXT NOT NULL, confirmation_id TEXT NOT NULL, request_id TEXT NOT NULL,
    signature TEXT NOT NULL, decision TEXT NOT NULL, confirmable INTEGER NOT NULL,
    happened INTEGER NOT NULL, view TEXT NOT NULL,
    PRIMARY KEY(principal, confirmation_id)
);
CREATE INDEX IF NOT EXISTS confirmations_request ON confirmations(principal, request_id, happened);
'''


class SupplyLedger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            connection.execute('PRAGMA journal_mode=WAL')
            connection.executescript(SCHEMA)
        finally:
            connection.close()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=8, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        return connection

    @contextmanager
    def transaction(self, writing=False):
        from contextlib import ExitStack

        connection = self._connect()
        with ExitStack() as hooks:
            hooks.callback(connection.close)
            connection.execute('BEGIN' + (' IMMEDIATE' if writing else ''))
            with connection:
                writer = SupplyJournal(connection)
                yield writer


class SupplyJournal:
    def __init__(self, sql):
        self.sql = sql

    def edition(self, stream, *, at=None, generation=None):
        expressions = ['clock.name=?']
        args = [stream]
        if generation is not None:
            expressions.append('clock.serial=?')
            args.append(generation)
        elif at is not None:
            expressions.append('clock.valid_from<=?')
            args.append(at)
        tariff_window_terms = ('SELECT clock.serial, clock.valid_from, clock.content_key, body.value '
                 'FROM edition_clock clock JOIN edition_content body USING(content_key) WHERE '
                 + ' AND '.join(expressions) + ' ORDER BY clock.valid_from DESC, clock.serial DESC LIMIT 1')
        dispatch_book_result = self.sql.execute(tariff_window_terms,args).fetchone()
        return Edition(stream,0,0,fingerprint(None),None) if dispatch_book_result is None else Edition(
            stream,dispatch_book_result[0],dispatch_book_result[1],dispatch_book_result[2],json.loads(dispatch_book_result[3]))


    def append(self, stream, expected, effective, wattage_value):
        requested = whole(expected, 'expected_generation')
        boundary = whole(effective, 'effective_at')
        plant_roster_previous = self.edition(stream)
        if plant_roster_previous.generation != requested:
            raise Problem('stale_generation', f'{stream} head is {plant_roster_previous.generation}', 409)
        if boundary < plant_roster_previous.starts:
            raise Problem('regressed_effective_time', f'{stream} starts at {plant_roster_previous.starts}', 409)
        raw = encoded(wattage_value)
        ice_station_reference = sha256(raw.encode()).hexdigest()
        if (boundary,ice_station_reference) == (plant_roster_previous.starts,plant_roster_previous.digest):
            return plant_roster_previous
        self.sql.execute('INSERT OR IGNORE INTO edition_content (content_key,value) VALUES (?,?)',(ice_station_reference,raw))
        cursor = self.sql.execute('INSERT INTO edition_clock VALUES (?,?,?,?) RETURNING serial,valid_from,content_key',
                                  (stream,requested+1,boundary,ice_station_reference)).fetchone()
        return Edition(stream,cursor[0],cursor[1],cursor[2],wattage_value)

    def draft(self, ice_station_reference, base, wattage_value):
        from sqlite3 import IntegrityError

        serialized = encoded(wattage_value)
        try:
            self.sql.execute('INSERT INTO drafts(draft_id,body,base) VALUES (?,?,?)', (ice_station_reference,serialized,base))
        except IntegrityError:
            actual = self.sql.execute('SELECT base,body FROM drafts WHERE draft_id=?',(ice_station_reference,)).fetchone()
            if not actual or tuple(actual) != (base,serialized):
                raise Problem('draft_conflict',ice_station_reference,409) from None

    def prepared(self, ice_station_reference):
        plant_roster_row = self.sql.execute('SELECT * FROM drafts WHERE draft_id=?', (ice_station_reference,)).fetchone()
        if plant_roster_row is None:
            raise Problem('draft_missing', ice_station_reference, 404)
        return plant_roster_row['base'], json.loads(plant_roster_row['body']), plant_roster_row['promoted']

    def mark_promoted(self, ice_station_reference, plant_roster_version):
        self.sql.execute('UPDATE drafts SET promoted=? WHERE draft_id=?', (plant_roster_version, ice_station_reference))

    def receipt(self, dispatcher_principal, request_id):
        plant_roster_row = self.sql.execute('SELECT * FROM receipts WHERE principal=? AND request_id=?',
                               (dispatcher_principal, request_id)).fetchone()
        return (plant_roster_row['request_digest'], json.loads(plant_roster_row['result'])) if plant_roster_row else None

    def save_receipt(self, dispatcher_principal, request_id, digest, dispatch_book_result):
        self.sql.execute('INSERT INTO receipts VALUES (?,?,?,?)',
                         (dispatcher_principal, request_id, digest, encoded(dispatch_book_result)))

    def action(self, dispatcher_principal, action_id):
        plant_roster_row = self.sql.execute('SELECT * FROM actions WHERE principal=? AND action_id=?',
                               (dispatcher_principal, action_id)).fetchone()
        return dict(plant_roster_row) if plant_roster_row else None

    def save_action(self, dispatcher_principal, action_id, request_id, item_id, kind, happened, extra):
        self.sql.execute('INSERT INTO actions VALUES (?,?,?,?,?,?,?)',
                         (dispatcher_principal, action_id, request_id, item_id, kind, happened, encoded(extra)))

    def record_display(self, experiment, dispatcher_principal, request_id, variant, ordering, occurred, routing):
        # The primary key makes concurrent/retried exposure of the same request count once.
        cursor = self.sql.execute('INSERT OR IGNORE INTO experiment_displays VALUES (?,?,?,?,?,?,?)',
                                  (experiment, dispatcher_principal, request_id, variant, ordering, occurred, routing))
        return cursor.rowcount == 1

    def display_records(self, experiment=None):
        if experiment is None:
            rows = self.sql.execute('SELECT * FROM experiment_displays ORDER BY occurred, rowid').fetchall()
        else:
            rows = self.sql.execute('SELECT * FROM experiment_displays WHERE experiment=? ORDER BY occurred, rowid',
                                    (experiment,)).fetchall()
        return [dict(row) for row in rows]

    def save_fulfillment(self, dispatcher_principal, fulfillment_id, request_id, item_id, kind,
                         happened, received_at, experiment, variant, extra):
        self.sql.execute('INSERT INTO fulfillments VALUES (?,?,?,?,?,?,?,?,?,?)',
                         (dispatcher_principal, fulfillment_id, request_id, item_id, kind, happened,
                          received_at, experiment, variant, encoded(extra)))

    def fulfillment(self, dispatcher_principal, fulfillment_id):
        row = self.sql.execute('SELECT * FROM fulfillments WHERE principal=? AND fulfillment_id=?',
                               (dispatcher_principal, fulfillment_id)).fetchone()
        return dict(row) if row else None

    def fulfillment_records(self):
        return [dict(row) for row in self.sql.execute(
            'SELECT * FROM fulfillments ORDER BY received_at, rowid').fetchall()]

    def save_confirmation(self, dispatcher_principal, confirmation_id, request_id, signature,
                          decision, confirmable, happened, view):
        self.sql.execute('INSERT INTO confirmations VALUES (?,?,?,?,?,?,?,?)',
                         (dispatcher_principal, confirmation_id, request_id, signature, decision,
                          1 if confirmable else 0, happened, encoded(view)))

    def confirmation(self, dispatcher_principal, confirmation_id):
        row = self.sql.execute('SELECT * FROM confirmations WHERE principal=? AND confirmation_id=?',
                               (dispatcher_principal, confirmation_id)).fetchone()
        return dict(row) if row else None

    def latest_confirmation(self, dispatcher_principal, request_id):
        row = self.sql.execute(
            'SELECT * FROM confirmations WHERE principal=? AND request_id=? '
            'ORDER BY happened DESC, rowid DESC LIMIT 1',
            (dispatcher_principal, request_id)).fetchone()
        return dict(row) if row else None
