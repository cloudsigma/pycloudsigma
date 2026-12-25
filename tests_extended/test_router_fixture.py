"""Synthetic only: exercise the real SDK down to Requests' adapter boundary."""

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from unittest.mock import call, patch

import requests
from urllib3.response import HTTPResponse

from ci import run_router_fixture as runner

ACCOUNT = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'
TARGET = 'bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb'
AUTH = ('qa@example.invalid', 'not-a-real-secret')
ROOT = 'https://next.cloudsigma.com/api/2.0/'
ROUTER = ROOT + 'virtual_routers/' + TARGET + '/'
SAMPLES = {
    'application-catalogue/': {'applications': [{'name': 'synthetic'}]},
    'backups/': {'objects': []},
    'ha/': {'enabled': False},
    'ipsec/capabilities/': {'objects': [{'supported': True}]},
    'ipsec/status/': {'objects': []},
    'policy-objects/': {'hosts': [], 'groups': []},
    'resource-profile/': {'cpu': 1000, 'memory': 1073741824},
    'routing/status/': {'routes': []},
    'service-capabilities/': {'services': {'ha': False}},
    'traffic-reporting/': {'enabled': False, 'revision': 3, 'retention_days': 7},
}


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.data = dict(account=ACCOUNT, router=TARGET, approval=runner.ACK, expires=int(time.time()) + 600)
        self.page = {'meta': {'limit': 1, 'offset': 0, 'total_count': 1},
                     'objects': [{'uuid': TARGET, 'owner': {'uuid': ACCOUNT}}]}
        self.payloads = {ROOT + 'profile/': {'uuid': ACCOUNT, 'email': AUTH[0]},
                         ROOT + 'virtual_routers/?limit=1': self.page,
                         **{ROUTER + suffix: value for suffix, value in SAMPLES.items()}}
        self.requests = []
        self.overrides = {}
        self.output = io.StringIO()
        for manager in (patch.object(requests.adapters.HTTPAdapter, 'send', side_effect=self.send),
                        patch.object(runner.time, 'sleep'), contextlib.redirect_stdout(self.output)):
            manager.__enter__()
            self.addCleanup(manager.__exit__, None, None, None)

    def send(self, req, **kw):
        self.assertEqual(kw, dict(stream=True, timeout=(4, 10), verify=True, proxies={}))
        self.assertEqual((req.method, req.body), ('GET', None))
        self.assertEqual(req.headers['Accept-Encoding'], 'identity')
        self.requests.append(req.url)
        status, payload, headers = self.overrides.get(len(self.requests), (200, self.payloads[req.url], {}))
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        response = requests.Response()
        response.status_code = status
        response.headers.update({'Content-Type': 'application/json', **headers})
        response.raw = HTTPResponse(body=io.BytesIO(raw), preload_content=False)
        return response

    def stopped(self, count):
        self.requests.clear()
        self.output.truncate(0)
        self.output.seek(0)
        with self.assertRaises((runner.Stop, KeyError, ValueError, TypeError)):
            runner.check(self.data, AUTH)
        self.assertEqual(len(self.requests), count)
        self.assertNotIn('paired 200', self.output.getvalue())

    def test_all_ten_pairs_installed_sdk_and_empty_envelopes(self):
        runner.check(self.data, AUTH)
        self.assertEqual(self.requests, [url for url in self.payloads for _ in range(2)])
        self.assertEqual(self.output.getvalue().count('paired 200'), 10)
        self.assertEqual(runner.time.sleep.call_args_list, [call(0.65)] * 23)
        for secret in (*AUTH, TARGET, ACCOUNT, 'synthetic'):
            self.assertNotIn(secret, self.output.getvalue())

    def test_profile_and_ownership_before_target(self):
        self.payloads[ROOT + 'profile/'] = {'uuid': TARGET}
        self.stopped(2)
        self.payloads[ROOT + 'profile/'] = {'uuid': ACCOUNT}
        for rows in ([], [{'uuid': ACCOUNT}], [{'uuid': TARGET, 'owner': {'uuid': TARGET}}],
                     [{'uuid': TARGET}] * 2):
            self.page['objects'] = rows
            self.stopped(4)

    def test_incomplete_or_ambiguous_page(self):
        for change in ({'next': 'https://example.invalid'}, {'offset': 1}, {'total_count': True},
                       {'total_count': 2}, {'limit': 0}):
            with patch.dict(self.page['meta'], change):
                self.stopped(4)

    def test_no_retries_redirect_or_credit_on_failure(self):
        for code in (202, 204, 301, 401, 403, 404, 405, 429, 500, 503):
            for index in (5, 6):
                self.overrides = {index: (code, AUTH[1], {'Location': 'https://example.invalid'})}
                self.stopped(index)
                self.assertNotIn(AUTH[1], self.output.getvalue())
                self.assertIn(str(code), self.output.getvalue())

    def test_bounded_json_and_quota(self):
        for body in (b'', b'{', b'{"x":1,"x":2}', b'x' * (runner.MAX_BYTES + 1),
                     {'error': 'unsupported'}, {'supported': False}, {'status': 'unsupported'}, {}, None, False):
            self.overrides = {5: (200, body, {})}
            self.stopped(5 if isinstance(body, bytes) else 6)
        for hdr in ({'Content-Encoding': 'gzip'}, {'Content-Length': '12345'},
                    {'Content-Type': 'text/html'}, {'Retry-After': '1'}, {'X-RateLimit-Remaining': '0'}):
            self.overrides = {5: (200, [], hdr)}
            self.stopped(5)

    def test_shape_value_and_decoded_result(self):
        for other in (1, True, 2.0, '2', [], {}):
            self.overrides = {5: (200, {'field': 2}, {}), 6: (200, {'field': other}, {})}
            self.stopped(6)
        self.overrides.clear()
        original = runner.VirtualRouter.application_catalogue

        def damaged(*args):
            original(*args)
            return {'applications': []}

        with patch.object(runner.VirtualRouter, 'application_catalogue', damaged):
            self.stopped(6)

    def test_block_writes_wrong_paths_bodies_and_proxy(self):
        url = ROUTER + 'ha/'
        for verb, destination, options in [('POST', url, {}), ('PUT', url, {}), ('DELETE', url, {}),
                                            ('GET', ROUTER, {}), ('GET', ROOT + 'virtual_routers/detail/', {}),
                                            ('GET', ROUTER + 'openvpn/profile/', {}),
                                            ('GET', ROUTER + 'traffic-reporting/events/', {}),
                                            ('GET', url, {'data': 'x'}), ('GET', url, {'verify': False}),
                                            ('GET', url, {'proxies': {'https': 'https://example.invalid'}})]:
            with runner.Guard(url, AUTH, self.fail) as session, self.assertRaises(runner.Stop):
                session.request(verb, destination, auth=AUTH, timeout=runner.TIMEOUT,
                                allow_redirects=False, **options)
        self.assertFalse(self.requests)

    def test_private_expiring_explicit_approval(self):
        with tempfile.TemporaryFile() as stream:
            for change in ({}, {'expires': 0}, {'expires': int(time.time()) + 10000}, {'router': ACCOUNT},
                           {'router': TARGET + '/detail'}, {'router': TARGET.upper()}, {'account': '0' * 36},
                           {'approval': 'yes'}, {'url': ROOT}):
                stream.seek(0)
                stream.truncate()
                stream.write(json.dumps({**self.data, **change}).encode())
                stream.seek(0)
                if change:
                    with self.assertRaises((ValueError, runner.Stop)):
                        runner.approval(stream)
                else:
                    self.assertEqual(runner.approval(stream), self.data)
            os.fchmod(stream.fileno(), 0o644)
            stream.seek(0)
            with self.assertRaises(runner.Stop):
                runner.approval(stream)
        self.assertFalse(self.requests)

    def test_documented_ha_and_settings_are_not_arbitrary_json(self):
        for suffix, payload in [('ha/', {'enabled': 0}), ('traffic-reporting/', {'revision': True}),
                                ('traffic-reporting/', {'revision': 1, 'events': []})]:
            with patch.dict(self.payloads, {ROUTER + suffix: payload}), self.assertRaises(runner.Stop):
                runner.check(self.data, AUTH)
            self.assertTrue(self.output.getvalue().endswith('failed 200 200\n'))

    def test_manual_entry_redacts_transport_errors(self):
        env = dict(CLOUDSIGMA_QA_USERNAME=AUTH[0], CLOUDSIGMA_QA_PASSWORD=AUTH[1])
        with tempfile.TemporaryFile() as stream, patch.dict(os.environ, env, clear=True), \
                patch.object(runner.sys, 'argv', ['runner']), patch.object(runner.sys, 'stdin') as stdin, \
                patch.object(runner.sys.stderr, 'isatty', return_value=True), \
                patch.object(runner.signal, 'alarm') as alarm, \
                patch.object(runner.Guard, 'send', side_effect=RuntimeError(str(AUTH) + TARGET)):
            stream.write(json.dumps(self.data).encode())
            stream.seek(0)
            stdin.buffer = stream
            self.assertEqual(runner.main(), 1)
            alarm.assert_called_once_with(180)
        self.assertIn('get failed', self.output.getvalue())
        for secret in (*AUTH, TARGET):
            self.assertNotIn(secret, self.output.getvalue())

    def test_deadline_prevents_send(self):
        with patch.object(runner.time, 'monotonic', side_effect=[0, 181]):
            self.stopped(0)

    def test_no_automation_or_unattended_entry(self):
        with patch.dict(os.environ, {'CI': 'true'}), patch.object(runner.sys, 'argv', ['runner']), \
                patch.object(runner.sys.stderr, 'isatty', return_value=True), \
                patch.object(runner, 'approval', side_effect=self.fail):
            self.assertEqual(runner.main(), 1)
        self.assertFalse(self.requests)

    def reject_pair(self, suffix, payload, *, malformed=False):
        url = ROUTER + suffix
        prior = list(self.payloads).index(url)
        first = 2 * prior + 1
        for sides in ((first, first + 1), (first,), (first + 1,)):
            with self.subTest(route=suffix, sides=sides):
                self.requests.clear()
                self.output.seek(0)
                self.output.truncate()
                self.overrides = {index: (200, payload, {}) for index in sides}
                with self.assertRaises(runner.Stop):
                    runner.check(self.data, AUTH)
                count = first if malformed and first in sides else first + 1
                self.assertEqual(self.requests, [u for u in self.payloads for _ in range(2)][:count])
                text = self.output.getvalue()
                self.assertEqual(text.count('paired 200'), prior - 2)
                self.assertIn(runner.ROUTES[suffix] + ' failed', text)
                for private in (*AUTH, TARGET, ACCOUNT, 'private-sentinel', 'ten router pairs passed'):
                    self.assertNotIn(private, text)

    def test_ipsec_singleton_rejects_error_and_unsupported(self):
        for suffix in ('ipsec/capabilities/', 'ipsec/status/'):
            for row in ({'error': 'private-sentinel'}, {'supported': False}, {'success': False},
                        {'status': ' ERROR ', 'value': 1}, {'supported': 0}, {'success': 'false'},
                        {'message': 'private-sentinel'}, None, {}, 'unsupported', []):
                self.reject_pair(suffix, {'objects': [row]})

    def test_collections_reject_mixed_and_nested_failures(self):
        for suffix in ('ipsec/capabilities/', 'ipsec/status/', 'backups/', 'application-catalogue/'):
            good = {'name': 'synthetic'}
            for bad in ({'errors': ['private-sentinel']}, {'supported': False},
                        {'objects': [{'exception': 'private-sentinel'}]}):
                self.reject_pair(suffix, {'objects': [good, bad]})
                if suffix != 'ipsec/capabilities/':
                    self.reject_pair(suffix, [bad, good])
            self.reject_pair(suffix, {'objects': [good], 'error': 'private-sentinel'})
        self.reject_pair('application-catalogue/', {'applications': [{'error': 'private-sentinel'}]})

    def test_strict_wire_stops_at_first_malformed_response(self):
        for token in (b'NaN', b'Infinity', b'-Infinity', b'1e999', b'-1e999', b'"\xff"',
                      b'{"supported":false,"supported":true}'):
            self.reject_pair('ipsec/capabilities/', b'{"objects":[{"value":' + token + b'}]}',
                             malformed=True)

    def test_empty_and_populated_collections_still_compare(self):
        for rows in ([], [{'name': 'synthetic'}], [{'name': 'one'}, {'name': 'two'}]):
            self.requests.clear()
            self.payloads[ROUTER + 'ipsec/capabilities/'] = {'objects': rows}
            self.payloads[ROUTER + 'ipsec/status/'] = rows
            self.payloads[ROUTER + 'backups/'] = rows
            self.payloads[ROUTER + 'application-catalogue/'] = []
            runner.check(self.data, AUTH)
            self.assertEqual(len(self.requests), 24)
