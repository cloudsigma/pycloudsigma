"""Synthetic installed-SDK field evidence at the real Requests adapter."""
import csv
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import requests

from cloudsigma.resource import CurrentUsage, Locations, Subscriptions
from cloudsigma.account_reads import PricingRead

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://fixture.invalid/api/2.0/'
LEDGER = ROOT / 'api_contract/field_evidence.json'


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ledger = json.loads(LEDGER.read_text())
        with (ROOT / 'api_contract/operations.csv').open(encoding='utf-8') as stream:
            cls.operations = {r['operation']: r for r in csv.DictReader(stream)}
        cls.contract = json.loads((ROOT / 'api_contract/contract.json').read_bytes())

    def setUp(self):
        self.session = requests.Session()
        self.addCleanup(self.session.close)
        self.adapter = self.session.get_adapter(BASE)
        cfg = dict(api_endpoint=BASE, username='synthetic', password='synthetic',
                   login_method='basic', session=self.session, retry_attempts=3)
        self.usage = CurrentUsage(**cfg)
        self.locations = Locations(**cfg)
        self.subscriptions = Subscriptions(**cfg)
        self.pricing = PricingRead(**cfg)

    def call(self, obj, method, operation, response, query=None):
        row = self.operations[operation]
        cls = type(obj)
        self.assertEqual(f'{cls.__module__}.{cls.__name__}.{method.__name__}',
                         'cloudsigma.' + row['binding'])
        verb, path = operation.split()
        calls = []
        def send(request, **kwargs):
            calls.append(request)
            self.assertEqual(request.method, verb)
            url = urlsplit(request.url)
            self.assertEqual(url._replace(query='').geturl(), BASE.rstrip('/') + path)
            expected_query = dict(query or {})
            if obj is self.subscriptions:
                expected_query['limit'] = 0
            self.assertCountEqual(parse_qsl(url.query, keep_blank_values=True),
                                  [(k, str(v)) for k, v in expected_query.items()])
            self.assertIsNone(request.body)
            out = requests.Response()
            out.request, out.url, out.status_code = request, request.url, 200
            out.headers['Content-Type'] = 'application/json'
            out._content = json.dumps(response).encode()
            return out
        with patch.object(obj, method.__name__, wraps=method) as invoked, \
                patch.object(self.adapter, 'send', side_effect=send):
            if obj is self.pricing:
                result = invoked(query_params=query)
            else:
                result = invoked(query)
            self.assertEqual(invoked.call_count, 1)
            self.assertEqual(len(calls), 1)
        return result

    def test_usage_nested_usage_counts_keep_integer_zero(self):
        op = 'GET /currentusage/'
        got = self.call(self.usage, self.usage.get, op, {
            'balance': {'balance': '12.30', 'currency': 'USD'},
            'usage': {'cpu': {'burst': 0, 'subscribed': 2, 'using': 1},
                      'mem': {'burst': 0, 'subscribed': 0, 'using': 0}}})
        cpu = got['usage']['cpu']
        self.assertEqual((cpu['subscribed'], cpu['using'], cpu['burst']), (2, 1, 0))
        self.assertIs(type(cpu['burst']), int)
        self.assertEqual(got['balance'], {'balance': '12.30', 'currency': 'USD'})
        self.assert_fields(self.id(), 'GET /currentusage/', {
            '$["balance"]["balance"]': (got['balance']['balance'], str),
            '$["balance"]["currency"]': (got['balance']['currency'], str),
            '$["usage"]["cpu"]["burst"]': (cpu['burst'], int),
            '$["usage"]["cpu"]["subscribed"]': (cpu['subscribed'], int),
            '$["usage"]["cpu"]["using"]': (cpu['using'], int)})

    def test_location_projection_and_page_metadata(self):
        op = 'GET /locations/'
        item = {'id': 'fixture-region', 'country_code': 'ZZ',
                'display_name': 'Synthetic region', 'api_endpoint': 'https://api.invalid/',
                'default_frontend_url': 'https://ui.invalid/',
                'documentation_url': 'https://docs.invalid/',
                'upload_url': 'https://upload.invalid/',
                'websocket_url': 'wss://socket.invalid/',
                'alternative_frontend_url': '', 'default_frontend_signup_url': ''}
        got = self.call(self.locations, self.locations.list_raw, op,
                        {'meta': {'limit': 1, 'offset': 0, 'total_count': 1}, 'objects': [item]},
                        {'limit': 1, 'offset': 0})
        self.assertEqual(got['meta']['total_count'], 1)
        self.assertEqual(got['objects'][0]['id'], item['id'])
        self.assertEqual(got['objects'][0]['country_code'], 'ZZ')
        self.assertEqual(got['objects'][0]['alternative_frontend_url'], '')
        self.assert_fields(self.id(), op, {
            '$["objects"][*]["id"]': (got['objects'][0]['id'], str),
            '$["objects"][*]["country_code"]': (got['objects'][0]['country_code'], str),
            '$["objects"][*]["alternative_frontend_url"]': (got['objects'][0]['alternative_frontend_url'], str),
            '$["meta"]["total_count"]': (got['meta']['total_count'], int)})

    def test_subscription_nullable_fields_false_and_string_amount(self):
        op = 'GET /subscriptions/'
        sub = {'uuid': 'sub-fixture', 'amount': '0.50', 'auto_renew': False,
               'discount_amount': None, 'discount_percent': None, 'discounts': None,
               'end_time': '2030-01-02T00:00:00Z', 'free_tier': False,
               'period': '1 month', 'price': '0.50', 'remaining': '0.50',
               'resource': 'ip', 'resource_uri': '/api/2.0/subscriptions/sub-fixture/',
               'start_time': '2030-01-01T00:00:00Z', 'status': 'active',
               'subscribed_object': None, 'was_billed': False, 'id': 'sub-fixture',
               'descendants': []}
        got = self.call(self.subscriptions, self.subscriptions.list_raw, op,
                        {'meta': {'limit': 1, 'offset': 0, 'total_count': 1},
                         'objects': [sub], 'price': '0.50'},
                        {'resource': 'ip', 'status': 'active'})
        row = got['objects'][0]
        self.assertIs(row['auto_renew'], False)
        self.assertIsNone(row['discount_amount'])
        self.assertIsNone(row['subscribed_object'])
        self.assertIs(type(row['amount']), str)
        self.assertEqual(row['amount'], '0.50')
        self.assertEqual(type(got['objects'][0]['subscribed_object']), type(None))
        self.assert_fields(self.id(), op, {
            '$["objects"][*]["amount"]': (row['amount'], str),
            '$["objects"][*]["auto_renew"]': (row['auto_renew'], bool),
            '$["objects"][*]["discount_amount"]': (row['discount_amount'], type(None)),
            '$["objects"][*]["subscribed_object"]': (row['subscribed_object'], type(None))})

    def test_pricing_page_zero_limit_and_integer_price_projection(self):
        op = 'GET /pricing/'
        item = {'id': 'fixture-price', 'resource': 'cpu', 'currency': 'USD',
                'unit': 'hour', 'price': '0.0001', 'level': 1, 'multiplier': 1}
        got = self.call(self.pricing, self.pricing.get, op,
                        {'meta': {'limit': 0, 'offset': 0, 'total_count': 1},
                         'current': {'cpu': 0}, 'next': {'cpu': 1}, 'objects': [item]},
                        {'limit': 0, 'offset': 0})
        self.assertEqual(got['current']['cpu'], 0)
        self.assertIs(type(got['current']['cpu']), int)
        self.assertEqual(got['objects'][0]['price'], '0.0001')
        self.assertEqual(got['meta']['total_count'], 1)
        self.assertIs(type(got['meta']['total_count']), int)
        self.assert_fields(self.id(), op, {
            '$["current"]["cpu"]': (got['current']['cpu'], int),
            '$["objects"][*]["price"]': (got['objects'][0]['price'], str),
            '$["meta"]["total_count"]': (got['meta']['total_count'], int)})

    def assert_fields(self, test_id, operation, actual):
        rows = [r for r in self.ledger['evidence'] if r['test_id'] == test_id]
        self.assertTrue(rows)
        self.assertTrue(all(r['operation'] == operation for r in rows))
        self.assertEqual({r['field_path'] for r in rows}, set(actual))
        for row in rows:
            value, kind = actual[row['field_path']]
            self.assertIs(type(value), kind)
            self.assertIn(kind.__name__, row['asserted_python_types'])

    def test_ledger_has_unique_current_leaf_pairs_and_exact_fixtures(self):
        ids = set()
        for row in self.ledger['evidence']:
            pair = (row['operation'], row['field_path'])
            self.assertNotIn(pair, ids)
            ids.add(pair)
            op = self.operations[row['operation']]
            self.assertEqual(row['test_id'].split('.')[0], 'test_field_evidence')
            self.assertEqual(set(row), {'operation', 'field_path', 'field_id', 'fixture_id', 'test_id', 'asserted_python_types'})
            self.assertIn(row['test_id'], (ROOT / 'ci/extended-tests.txt').read_text().splitlines())
            indexes = [int(x) for x in op['contract_indexes'].split(' | ') if x]
            fields = [f for f in self.contract['response_fields']
                      if f['operation_id'] in {self.contract['operations'][i]['operation_id'] for i in indexes}
                      and f['field_path'] == row['field_path']]
            matches = [f for f in fields if f['field_id'] == row['field_id'] and row['fixture_id'] in f['fixture_ids']]
            self.assertEqual(len(matches), 1, pair)
            self.assertEqual(op['scope'], 'current')
            documented = {'string': str, 'integer': int, 'boolean': bool, 'null': type(None)}
            asserted_types = set(row['asserted_python_types'])
            observed_types = {documented[t].__name__ for t in matches[0]['observed_types']}
            self.assertLessEqual(asserted_types, observed_types)
        self.assertEqual(len(ids), len(self.ledger['evidence']))
        self.assertGreater(len(ids), 0)
        self.assertEqual(set(self.ledger), {'schema_version', 'evidence', 'fixtures', 'excluded_live_claims', 'live'})
        self.assertEqual(self.ledger['schema_version'], 1)
        self.assertEqual(self.ledger['excluded_live_claims'], [])
        prefix = 'test_field_evidence.EvidenceTests.'
        expected_tests = {prefix + name for name in (
            'test_usage_nested_usage_counts_keep_integer_zero',
            'test_location_projection_and_page_metadata',
            'test_subscription_nullable_fields_false_and_string_amount',
            'test_pricing_page_zero_limit_and_integer_price_projection')}
        self.assertEqual({r['test_id'] for r in self.ledger['evidence']}, expected_tests)
        self.assertEqual(len(self.ledger['fixtures']), len({r['fixture_id'] for r in self.ledger['fixtures']}))
        self.assertTrue(all(set(r) == {'fixture_id', 'sha256'} for r in self.ledger['fixtures']))
        self.assertEqual({r['fixture_id'] for r in self.ledger['fixtures']},
                         {r['fixture_id'] for r in self.ledger['evidence']})
        self.assertIs(self.ledger['live'], False)
        for fixture in self.ledger['fixtures']:
            path = ROOT / 'api_contract/fixtures/response' / (fixture['fixture_id'] + '.json')
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), fixture['sha256'])
