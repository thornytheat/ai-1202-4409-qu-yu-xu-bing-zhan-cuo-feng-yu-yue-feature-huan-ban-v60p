from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from urllib.parse import parse_qs, urlsplit

from .storage import Problem, encoded


ROOT_ROUTE = '/api/supply'
MAX_BODY = 1_000_000
LOG = logging.getLogger(__name__)


class Service(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, desk, operator=None, readers=None):
        self.desk = desk
        self.operator = operator
        self.readers = readers or {}
        super().__init__(address, JSONHandler)

    def principal(self, authorization, operator=False):
        from re import fullmatch, IGNORECASE

        if authorization is None and not operator:
            return 'reader'
        matched = fullmatch(r'Bearer ([!-~]+)',authorization or '',IGNORECASE)
        if matched is None:
            raise Problem('unauthenticated','request bearer key is missing',401)
        value = matched[1]
        if not operator:
            for name in self.readers:
                if compare_digest(value,self.readers[name]):
                    return name
            raise Problem('unauthenticated','reader not recognized',401)
        if compare_digest(value,self.operator or ''):
            return 'operator'
        raise Problem('operator_required','valid operator proof required',403)

    def routes(self):
        base = ['GET /healthz', 'GET /routes', f'POST {ROOT_ROUTE}', f'GET {ROOT_ROUTE}/receipt?request_id=…',
                f'POST {ROOT_ROUTE}/feedback', f'POST {ROOT_ROUTE}/confirm', f'GET {ROOT_ROUTE}/confirmation?request_id=…',
                f'POST {ROOT_ROUTE}/fulfillment', f'GET {ROOT_ROUTE}/experiment/report',
                'GET /api/admin/editions', 'GET /api/admin/experiment/report']
        return base + [f'POST /api/admin/{name}' for name in self.desk.commands]


class JSONHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def log_message(self, format, *args):
        if len(args) >= 2:
            LOG.info('HTTP %s %s', self.command, args[1])

    def send_json(self, status, response):
        body = encoded(response).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','private, no-store')
        self.end_headers()
        self.wfile.write(body)

    def payload(self):
        if self.headers.get('Content-Type', '').partition(';')[0].strip().lower() != 'application/json':
            raise Problem('invalid_content_type', 'expected application/json', 415)
        declared = self.headers.get('Content-Length', '')
        if not declared.isascii() or len(declared) > 12 or not declared.isdecimal():
            raise Problem('length_required', 'send a bounded Content-Length', 411)
        length = int(declared)
        if not 0 < length <= MAX_BODY:
            raise Problem('oversize_body', 'payload size is outside the accepted range', 413)
        try:
            payload = self.rfile.read(length)
            return json.loads(payload.decode('utf-8'), parse_constant=reject_number)
        except (UnicodeError, ValueError, RecursionError) as error:
            raise Problem('invalid_json', 'payload is not a UTF-8 JSON document', 400) from error

    def dispatch(self):
        operator_prefix = '/api/admin/'
        found = urlsplit(self.path)
        server = self.server
        if self.command == 'GET' and found.path == '/healthz':
            return {'status': 'ok', 'service': 'icebank', 'engine': 'sqlite-wal'}
        if self.command == 'GET' and found.path == '/routes':
            return {'routes': server.routes()}
        if found.path.startswith(operator_prefix):
            server.principal(self.headers.get('Authorization'), operator=True)
            operation = found.path.removeprefix(operator_prefix)
            if self.command == 'GET' and operation == 'editions':
                return server.desk.editions()
            if self.command == 'GET' and operation in ('experiment/report', 'experiments/report', 'experiment', 'experiments'):
                return server.desk.experiment_report()
            if self.command == 'POST' and operation in server.desk.commands:
                return server.desk.manage(operation, self.payload())
        if found.path == ROOT_ROUTE and self.command == 'POST':
            return server.desk.search(self.payload(), server.principal(self.headers.get('Authorization')))
        if found.path == ROOT_ROUTE + '/feedback' and self.command == 'POST':
            return server.desk.feedback(server.principal(self.headers.get('Authorization')), self.payload())
        if found.path in (ROOT_ROUTE + '/confirm', ROOT_ROUTE + '/confirmation') and self.command == 'POST':
            return server.desk.confirm(server.principal(self.headers.get('Authorization')), self.payload())
        if found.path in (ROOT_ROUTE + '/fulfillment', ROOT_ROUTE + '/fulfillments') and self.command == 'POST':
            return server.desk.fulfillment(server.principal(self.headers.get('Authorization')), self.payload())
        if found.path in (ROOT_ROUTE + '/experiment/report', ROOT_ROUTE + '/experiments/report',
                          ROOT_ROUTE + '/experiment', ROOT_ROUTE + '/experiments') and self.command == 'GET':
            server.principal(self.headers.get('Authorization'))
            return server.desk.experiment_report()
        if found.path == ROOT_ROUTE + '/confirmation' and self.command == 'GET':
            actor = server.principal(self.headers.get('Authorization'))
            parameters = parse_qs(found.query, keep_blank_values=True, max_num_fields=8)
            ids = parameters.get('request_id', [])
            if len(ids) != 1:
                raise Problem('invalid_request_id', 'send one receipt identifier', 400)
            return server.desk.confirmation_view(actor, ids[0])
        if found.path == ROOT_ROUTE + '/receipt' and self.command == 'GET':
            actor = server.principal(self.headers.get('Authorization'))
            parameters = parse_qs(found.query, keep_blank_values=True, max_num_fields=8)
            ids = parameters.get('request_id', [])
            if len(ids) != 1:
                raise Problem('invalid_request_id', 'send one receipt identifier', 400)
            return server.desk.receipt(actor, ids[0])
        raise Problem('route_missing', 'consult GET /routes', 404)

    def respond(self):
        try:
            result = self.dispatch()
        except (ValueError, TimeoutError) as rejection:
            if isinstance(rejection,Problem):
                reply = (rejection.status,{'error':rejection.code,'detail':str(rejection)})
            else:
                reply = (400,{'error':'bad_request'})
        else:
            reply = (200,result)
        try:
            self.send_json(*reply)
        except ConnectionError:
            return

    do_GET = respond
    do_POST = respond


def reject_number(value):
    raise ValueError(f'{value} is not a JSON number')


def credentials():
    operator = os.getenv('SEARCH_OPERATOR_KEY') or None
    tokens = json.loads(os.getenv('SEARCH_READER_KEYS') or '{}')
    if not isinstance(tokens, dict) or any(not isinstance(key, str) or not key.isascii() or not key
                                           for key in tokens.values()):
        raise ValueError('SEARCH_READER_KEYS must map principal names to ASCII keys')
    if operator and not operator.isascii():
        raise ValueError('SEARCH_OPERATOR_KEY must be ASCII')
    if len(set(tokens.values())) != len(tokens) or (operator is not None and operator in tokens.values()):
        raise ValueError('reader and operator keys must be distinct')
    if 'reader' in tokens:
        raise ValueError('reader is reserved for anonymous public access')
    return operator, tokens
