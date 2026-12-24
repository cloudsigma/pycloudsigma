"""Synthetic SDK behavior at the Requests adapter boundary, not provider evidence."""
import csv
import json
import unittest
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import requests

from cloudsigma import errors
from cloudsigma.resource import Server, Snapshot, SubscriptionCalculator
from cloudsigma.virtual_router import VirtualRouter

CONTRACT = Path(__file__).resolve().parents[1] / 'api_contract'
BASE = 'https://fixture.invalid/api/2.0/'
REQUEST_ID = 'synthetic-field-contract'
SERVER = 'GET /servers/{id}/'
DETAIL = 'GET /snapshots/detail/'
CREATE = 'POST /snapshots/'
QUOTE = 'POST /subscriptioncalculator/'


@dataclass
class Reply:
    payload: object
    query: dict = None
    body: dict = None
    status: int = 200
    identifier: str = ''


def page(offset, total, *items):
    return {'meta': {'limit': 2, 'offset': offset, 'total_count': total},
            'objects': list(items)}


class FieldContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (CONTRACT / 'operations.csv').open(encoding='utf-8', newline='') as stream:
            cls.rows = {r['operation']: r for r in csv.DictReader(stream) if r['scope'] == 'current'}
        cls.matrix = json.loads((CONTRACT / 'contract.json').read_bytes())

    def setUp(self):
        session = requests.Session()
        self.addCleanup(session.close)
        self.adapter = session.get_adapter(BASE)
        config = dict(api_endpoint=BASE, username='fixture', password='synthetic',
                      login_method='basic', session=session, retry_attempts=3)
        self.servers = Server(**config)
        self.snapshots = Snapshot(**config)
        self.calculator = SubscriptionCalculator(**config)
        self.routers = VirtualRouter(**config)

    def observed(self, operation, field_path, kind):
        """Check a pinned example's field/type, not a schema requirement."""
        indexes = self.rows[operation]['contract_indexes'].split(' | ')
        ids = {self.matrix['operations'][int(i)]['operation_id'] for i in indexes}
        types = {t for row in self.matrix['response_fields']
                 if row['operation_id'] in ids and row['field_path'] == field_path
                 for t in row['observed_types']}
        self.assertIn(kind, types, (operation, field_path))

    @contextmanager
    def wire(self, method, operation, *replies):
        """Require this binding (including iterator delegation) and every prepared request."""
        obj, name = method.__self__, method.__name__
        cls = type(obj)
        binding = f'{cls.__module__}.{cls.__name__}.{name}'
        self.assertEqual(binding, 'cloudsigma.' + self.rows[operation]['binding'])
        verb, path = operation.split()
        pending = iter(replies)

        def send(request, **kwargs):
            reply = next(pending, None)
            self.assertIsNotNone(reply, 'unexpected extra dispatch')
            self.assertEqual(request.method, verb)
            url = urlsplit(request.url)
            expected = BASE.rstrip('/') + path.format(id=reply.identifier)
            self.assertEqual(url._replace(query='').geturl(), expected)
            pairs = [] if url.query == '' else parse_qsl(
                url.query, keep_blank_values=True, strict_parsing=True)
            self.assertCountEqual(pairs,
                                  [(k, str(v)) for k, v in (reply.query or {}).items()])
            if reply.body is None:
                self.assertIsNone(request.body)
            else:
                self.assertEqual(request.headers['Content-Type'], 'application/json')
                self.assertEqual(json.loads(request.body, parse_float=Decimal), reply.body)
            response = requests.Response()
            response.request = request
            response.url = request.url
            response.status_code = reply.status
            response.headers.update({'Content-Type': 'application/json', 'X-REQUEST-ID': REQUEST_ID})
            response._content = (reply.payload if isinstance(reply.payload, bytes)
                                 else json.dumps(reply.payload).encode())
            return response

        with patch.object(obj, name, wraps=method) as invoked, \
                patch.object(self.adapter, 'send', side_effect=send) as sent:
            yield invoked
            self.assertEqual(invoked.call_count, len(replies))
            self.assertEqual(sent.call_count, len(replies))

    def test_server_drive_to_snapshot_definition_and_detail(self):
        self.observed(SERVER, '$["drives"][*]["drive"]["uuid"]', 'string')
        self.observed(CREATE, '$["objects"][*]["drive"]["uuid"]', 'string')
        server = {'uuid': 'server-a', 'owner': {'uuid': 'owner-a'}, 'drives': [
            {'device': 'disk', 'drive': {'uuid': 'drive-a'}},
            {'device': 'disk', 'drive': {'uuid': 'drive-b'}}]}
        with self.wire(self.servers.get, SERVER, Reply(server, identifier='server-a')) as get:
            detail = get('server-a')
        self.assertEqual(detail['uuid'], 'server-a')
        self.assertEqual([d['drive']['uuid'] for d in detail['drives']], ['drive-a', 'drive-b'])
        parent = detail['drives'][1]['drive']['uuid']
        definition = {'drive': parent, 'name': 'checkpoint', 'meta': {'purpose': 'offline'}}
        snapshot = {'uuid': 'snapshot-b', 'drive': {'uuid': 'drive-b'},
                    'owner': {'uuid': 'owner-a'}, 'allocated_size': None}
        create = Reply({'objects': [snapshot]}, status=201, body={
            'drive': 'drive-b', 'name': 'checkpoint', 'meta': {'purpose': 'offline'}})
        with self.wire(self.snapshots.create_definition, CREATE, create) as post:
            created = post(definition)
        self.assertEqual(created['uuid'], 'snapshot-b')
        self.assertEqual(created['drive']['uuid'], parent)
        read = Reply(snapshot, identifier='snapshot-b')
        with self.wire(self.snapshots.get, 'GET /snapshots/{id}/', read) as get:
            fetched = get(created['uuid'])
        self.assertEqual(fetched['drive']['uuid'], parent)
        self.assertEqual(fetched['owner']['uuid'], detail['owner']['uuid'])
        self.assertEqual(fetched['uuid'], created['uuid'])
        self.assertIsNone(fetched['allocated_size'])

    def test_server_pages_keep_owners_and_advance_by_consumed_count(self):
        one = page(2, 5, {'uuid': 's2', 'owner': {'uuid': 'owner-b'}})
        two = page(3, 5, {'uuid': 's3', 'owner': {'uuid': 'owner-a'}},
                   {'uuid': 's4', 'owner': {'uuid': 'owner-b'}})
        with self.wire(self.servers.list_raw, 'GET /servers/',
                       Reply(one, {'limit': 2, 'offset': 2}), Reply(two, {'limit': 2, 'offset': 3})):
            pages = list(self.servers.iter_pages(limit=2, offset=2, max_pages=2))
        self.assertEqual([p['meta']['offset'] for p in pages], [2, 3])
        self.assertEqual([(s['uuid'], s['owner']['uuid']) for p in pages for s in p['objects']],
                         [('s2', 'owner-b'), ('s3', 'owner-a'), ('s4', 'owner-b')])

    def test_snapshot_filter_and_parent_across_pages(self):
        self.observed(DETAIL, '$["objects"][*]["drive"]["uuid"]', 'string')
        self.observed(DETAIL, '$["objects"][*]["allocated_size"]', 'integer')
        first = page(1, 4, {'uuid': 'a', 'drive': {'uuid': 'disk'}},
                     {'uuid': 'b', 'drive': {'uuid': 'disk'}, 'allocated_size': None})
        last = page(3, 4, {'uuid': 'c', 'drive': {'uuid': 'disk'}, 'allocated_size': 0})
        filters = {'drive': 'disk'}
        with self.wire(self.snapshots.list_detail_raw, DETAIL,
                       Reply(first, {'drive': 'disk', 'limit': 2, 'offset': 1}),
                       Reply(last, {'drive': 'disk', 'limit': 2, 'offset': 3})):
            items = list(self.snapshots.iter_items(filters, detail=True, limit=2, offset=1))
        self.assertEqual(filters, {'drive': 'disk'})
        self.assertEqual([(s['uuid'], s['drive']['uuid']) for s in items],
                         [('a', 'disk'), ('b', 'disk'), ('c', 'disk')])
        self.assertNotIn('allocated_size', items[0])
        self.assertIsNone(items[1]['allocated_size'])
        self.assertIs(type(items[2]['allocated_size']), int)
        self.assertEqual(items[2]['allocated_size'], 0)

    def test_malformed_second_page_never_yields_a_snapshot(self):
        for invalid in (dict(page(2, 3), objects=None), page(1, 3, {'uuid': 'bad-offset'}),
                        page(2, 2, {'uuid': 'over-total'})):
            with self.subTest(invalid=invalid), self.wire(
                    self.snapshots.list_detail_raw, DETAIL,
                    Reply(page(1, 3, {'uuid': 'ok'}), {'limit': 2, 'offset': 1}),
                    Reply(invalid, {'limit': 2, 'offset': 2})):
                items = self.snapshots.iter_items(detail=True, limit=2, offset=1)
                self.assertEqual(next(items)['uuid'], 'ok')
                with self.assertRaises(errors.ApiClientError):
                    next(items)

    def test_snapshot_permission_errors_stop_traversal(self):
        for status, kind in ((401, errors.AuthError), (403, errors.PermissionError)):
            with self.subTest(status=status), self.wire(
                    self.snapshots.list_detail_raw, DETAIL,
                    Reply(page(0, 2, {'uuid': 'visible'}), {'limit': 2, 'offset': 0}),
                    Reply({'objects': []}, {'limit': 2, 'offset': 1}, status=status)):
                items = self.snapshots.iter_items(detail=True, limit=2)
                self.assertEqual(next(items)['uuid'], 'visible')
                with self.assertRaises(kind) as caught:
                    next(items)
                self.assertEqual(caught.exception.status_code, status)
                request_id = (caught.exception.response_request_id if status == 401
                              else caught.exception.request_id)
                self.assertEqual(request_id, REQUEST_ID)

    def test_snapshot_create_failures_never_replayed(self):
        for status, kind in ((403, errors.PermissionError), (404, errors.ClientError),
                             (409, errors.ClientError), (429, errors.ClientError),
                             (503, errors.ServerError), (201, requests.exceptions.JSONDecodeError)):
            reply = Reply(b'{', body={'drive': 'disk', 'name': 'probe', 'meta': {}}, status=status)
            with self.subTest(status=status), self.wire(self.snapshots.create_definition,
                                                       CREATE, reply) as post:
                with self.assertRaises(kind) as caught:
                    post({'drive': 'disk', 'name': 'probe', 'meta': {}})
                self.assertEqual(caught.exception.status_code, status)
                self.assertEqual(caught.exception.request_id, REQUEST_ID)

    def test_calculator_decimal_aggregate_and_items(self):
        # Synthetic numeric variant: neither binary float nor recomputing a sum is acceptable.
        quote = (b'{"price":9.0000000000000000007,"objects":['
                 b'{"resource":"cpu","price":3.1250000000000000001},'
                 b'{"resource":"memory","price":4.8750000000000000002}]}')
        definitions = [{'amount': Decimal('1.0000000000000000009'), 'period': '30 days',
                        'resource': 'cpu'}, {'amount': 2, 'period': '30 days', 'resource': 'memory'}]
        expected = {'objects': [{'resource': 'cpu', 'amount': Decimal('1.0000000000000000009'),
                                 'period': '30 days'},
                                {'resource': 'memory', 'amount': 2, 'period': '30 days'}]}
        with self.wire(self.calculator.calculate_raw, QUOTE, Reply(quote, body=expected)) as calc:
            result = calc(definitions)
        self.assertEqual([obj['resource'] for obj in result['objects']], ['cpu', 'memory'])
        prices = [result['price']] + [obj['price'] for obj in result['objects']]
        self.assertEqual(prices, [Decimal('9.0000000000000000007'), Decimal('3.1250000000000000001'),
                                  Decimal('4.8750000000000000002')])
        for price in prices:
            self.assertIs(type(price), Decimal)

    def test_calculator_string_prices_stay_strings(self):
        self.observed(QUOTE, '$["price"]', 'string')
        self.observed(QUOTE, '$["objects"][*]["price"]', 'string')
        reply = Reply({'price': '7.0000', 'objects': [{'price': '6.0500'}]},
                      body={'objects': [{'resource': 'cpu', 'amount': 2, 'period': '30 days'}]})
        with self.wire(self.calculator.calculate_raw, QUOTE, reply) as calc:
            result = calc({'amount': 2, 'period': '30 days', 'resource': 'cpu'})
        self.assertEqual((result['price'], result['objects'][0]['price']), ('7.0000', '6.0500'))

    def test_router_collection_to_nested_detail(self):
        summary = page(2, 3, {'uuid': 'edge', 'state': 'stopped'})
        with self.wire(self.routers.list_raw, 'GET /virtual_routers/',
                       Reply(summary, {'limit': 2, 'offset': 2})) as read:
            result = read({'limit': 2, 'offset': 2})
        self.assertEqual(result['meta'], {'limit': 2, 'offset': 2, 'total_count': 3})
        router = result['objects'][0]
        payload = {'uuid': 'edge', 'state': 'stopped', 'configuration': {
            'firewall': {'active': False}, 'lan_interface': [
                {'name': 'inside', 'ip_address': '192.0.2.1/24', 'vlan': None}]},
            'unknown_extension': {'revision': 7}}
        with self.wire(self.routers.get, 'GET /virtual_routers/{id}/',
                       Reply(payload, identifier='edge')) as get:
            detail = get(router['uuid'])
        self.assertEqual((detail['uuid'], detail['state']), (router['uuid'], router['state']))
        config = detail['configuration']
        self.assertIs(config['firewall']['active'], False)
        self.assertEqual(config['lan_interface'][0]['ip_address'], '192.0.2.1/24')
        self.assertIsNone(config['lan_interface'][0]['vlan'])
        self.assertEqual(detail['unknown_extension']['revision'], 7)

    def test_router_packages_preserve_slot_types(self):
        payload = {'packages': [{'resource': 'fixture', 'price': '1.2500'}],
                   'slots': [{'subscription_id': 9007199254740993, 'available': False}],
                   'revision': 9}
        with self.wire(self.routers.packages, 'GET /virtual_routers/packages/', Reply(payload)) as get:
            result = get()
        self.assertEqual(result['packages'][0]['price'], '1.2500')
        self.assertIs(result['slots'][0]['available'], False)
        self.assertEqual(result['slots'][0]['subscription_id'], 9007199254740993)
        self.assertEqual(result['revision'], 9)
