"""Exercise Requests preparation, response hooks and streaming without a network."""
import io
import json
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import requests

from cloudsigma.errors import ApiClientError, AuthError, ClientError
from cloudsigma.virtual_router import VirtualRouter

ROOT = 'https://fixture.invalid/api/2.0/'
ROUTER = ROOT + 'virtual_routers/router-1/'
REPORT = ROUTER + 'traffic-reporting/'
PROFILE = b'client\r\nremote vpn.invalid\r\n# private-fixture\r\n'
PROFILE_TYPE = 'application/x-openvpn-profile'
CURSORS = {'X-Next-Cursor': '11', 'X-Has-More': 'true', 'X-Cursor-Gap': '1', 'X-Source-Gaps': '2'}
CSV = b'id,application\r\n10,"alpha,beta"\r\n'
NDJSON = b'{"id":9}\n{"id":11}\n'
SETTINGS = {'expected_revision': 4, 'enabled': True, 'retention_days': 7, 'max_events': 10000}


class WireTests(unittest.TestCase):
    def setUp(self):
        self.session = requests.Session()
        self.addCleanup(self.session.close)
        self.send = Mock()
        self.session.get_adapter(ROOT).send = self.send
        self.router = VirtualRouter(api_endpoint=ROOT, username='owner', password='synthetic',
                                    session=self.session, login_method='basic', retry_attempts=3,
                                    timeout=(3, 7), request_log_level='INFO')

    def reply(self, body, mime='application/json', status=200, **headers):
        response = requests.Response()
        response.status_code = status
        response.headers.update({'Content-Type': mime, **headers})
        response.raw = io.BytesIO(body)
        response.close = Mock(wraps=response.close)
        self.send.reset_mock()
        self.send.return_value = response
        return response

    def wire(self, method, url, **query):
        self.send.assert_called_once()
        req = self.send.call_args.args[0]
        self.assertEqual((req.method, req.url.partition('?')[0]), (method, url))
        self.assertEqual(parse_qs(urlsplit(req.url).query), {k: [str(v)] for k, v in query.items()})
        self.assertTrue(req.headers['Authorization'].startswith('Basic '))
        self.assertEqual(self.send.call_args.kwargs['timeout'], (3, 7))
        return req

    def profile(self, **kwargs):
        return self.router.download_openvpn_profile('router-1', max_bytes=len(PROFILE), **kwargs)

    def export(self, format='ndjson', **kwargs):
        return self.router.export_traffic_events('router-1', format=format, max_bytes=1024, **kwargs)

    def test_settings_read_and_guarded_write(self):
        self.reply(b'{"revision":4}')
        self.assertEqual(self.router.traffic_reporting('router-1'), {'revision': 4})
        self.wire('GET', REPORT)
        self.reply(b'{"revision":5}')
        result = self.router.update_traffic_reporting('router-1', **SETTINGS, otp='123456')
        self.assertEqual(result, {'revision': 5})
        req = self.wire('PUT', REPORT)
        self.assertEqual(json.loads(req.body), SETTINGS)
        self.assertEqual(req.headers['OTP'], '123456')

    def test_conflict_never_refreshes_or_replays(self):
        self.reply(b'{"error":"TRAFFIC_RETENTION_CONFLICT"}', status=409)
        with self.assertRaises(ClientError) as caught:
            self.router.update_traffic_reporting('router-1', **SETTINGS)
        self.assertEqual(caught.exception.status_code, 409)
        self.wire('PUT', REPORT)

    def test_settings_bounds(self):
        for field, value in [('retention_days', 0), ('retention_days', 31), ('max_events', 999),
                             ('max_events', 100001), ('enabled', 1), ('expected_revision', False)]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.router.update_traffic_reporting('router-1', **{**SETTINGS, field: value})
        self.send.assert_not_called()

    def test_summary_timestamp_queries(self):
        params = dict(since='2026-10-01T10:00:00+02:00', until='2026-10-03T10:00:00Z', top=50)
        self.reply(b'{"objects":[1],"total":9}')
        self.assertEqual(self.router.traffic_summary('router-1', **params), {'objects': [1], 'total': 9})
        self.wire('GET', REPORT + 'summary/', **params)

    def test_json_cursor_and_gaps_are_not_unwrapped(self):
        page = dict(objects=[{'id': 42}], next_cursor=42, has_more=True, cursor_gap=True, source_gaps=3)
        self.reply(json.dumps(page).encode())
        filters = dict(after=3, limit=1, application='a + b', source='domain', action='observed')
        self.assertEqual(self.router.traffic_events('router-1', **filters), page)
        self.wire('GET', REPORT + 'events/', format='json', **filters)
        self.reply(b'{"next_cursor":42,"has_more":false,"objects":[]}')
        self.assertFalse(self.router.traffic_events('router-1', after=page['next_cursor'])['has_more'])
        self.wire('GET', REPORT + 'events/', after=42, limit=200, format='json')

    def test_terminal_json_cursor_cannot_roll_back(self):
        self.reply(b'{"next_cursor":2,"has_more":false,"objects":[]}')
        with self.assertRaises(ApiClientError):
            self.router.traffic_events('router-1', after=10)
        self.send.assert_called_once()

    def test_terminal_export_cursors_cannot_roll_back(self):
        for fmt, mime, body in [('csv', 'text/csv', b'id,application\r\n'),
                                ('ndjson', 'application/x-ndjson', b'')]:
            with self.subTest(format=fmt):
                headers = {**CURSORS, 'X-Has-More': 'false', 'X-Cursor-Gap': 'false',
                           'X-Source-Gaps': '0', 'X-Next-Cursor': '2'}
                response = self.reply(body, mime, **headers)
                with self.assertRaises(ApiClientError):
                    self.export(fmt, after=10)
                response.close.assert_called_once()
                self.reply(body, mime, **headers)
                page = self.export(fmt, after=2)
                self.assertEqual((page.next_cursor, page.has_more, page.data), (2, False, body))

    def test_openvpn_401_keeps_only_safe_diagnostics(self):
        self.reply(b'echo synthetic-only', status=401, **{'X-Request-ID': 'router-401'})
        with self.assertRaises(AuthError) as caught:
            self.router.add_openvpn_user('router-1', 'alice', password='synthetic-only')
        error = caught.exception
        self.assertEqual(error.args, ('OpenVPN user request failed', 401, ''))
        self.assertEqual(error.response_request_id, 'router-401')
        self.assertFalse(hasattr(error, 'response_body'))
        self.assertIsNone(error.__context__)
        self.assertNotIn('synthetic-only', repr(vars(error)))
        self.send.assert_called_once()

    def test_json_invalid_pagination(self):
        for body in (b'{}', b'{"next_cursor":1,"has_more":true}', b'{"next_cursor":3,"has_more":"0"}'):
            self.reply(body)
            with self.assertRaises(ApiClientError):
                self.router.traffic_events('router-1', after=1)

    def test_bad_queries_and_budgets_are_local_errors(self):
        for params in [dict(limit=0), dict(limit=1001), dict(after=-1), dict(action='deny'),
                       dict(source='other'), dict(application=['a'])]:
            with self.assertRaises(ValueError):
                self.export(**params)
        for params in [dict(top=True), dict(top=51), dict(since='2026-10-01T10:00:00')]:
            with self.assertRaises(ValueError):
                self.router.traffic_summary('router-1', **params)
        with self.assertRaises(ValueError):
            self.export('json')
        for value in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                self.router.download_openvpn_profile('router-1', max_bytes=value)
        self.send.assert_not_called()

    def test_csv_page(self):
        r = self.reply(CSV, 'text/csv; charset=utf-8', **CURSORS)
        page = self.export('csv', after=2, source='tls', action='unknown')
        self.assertEqual(page.data, CSV)
        self.assertNotIn('alpha', repr(page))
        self.assertEqual((page.next_cursor, page.has_more, page.cursor_gap, page.source_gaps),
                         (11, True, True, 2))
        self.wire('GET', REPORT + 'events/', after=2, limit=200, format='csv', source='tls', action='unknown')
        r.close.assert_called_once()

    def test_ndjson_page_and_empty_final_page(self):
        self.reply(NDJSON, 'application/x-ndjson', **CURSORS)
        page = self.export()
        self.assertEqual(page.data, NDJSON)
        self.wire('GET', REPORT + 'events/', after=0, limit=200, format='ndjson')
        self.reply(b'', 'application/ndjson', **{**CURSORS, 'X-Has-More': '0', 'X-Cursor-Gap': 'false'})
        end = self.export(after=page.next_cursor)
        self.assertEqual((end.data, end.has_more, end.cursor_gap), (b'', False, False))
        self.wire('GET', REPORT + 'events/', after=11, limit=200, format='ndjson')

    def test_invalid_export_metadata(self):
        for key, value in [('X-Next-Cursor', '0'), ('X-Cursor-Gap', ''), ('X-Source-Gaps', '-1'),
                           ('X-Has-More', 'yes')]:
            r = self.reply(CSV, 'text/csv', **{**CURSORS, key: value})
            with self.assertRaises(ApiClientError):
                self.export('csv')
            r.close.assert_called_once()

    def test_bad_export_payloads(self):
        for body, fmt, mime in [(b'{}', 'csv', 'text/csv'), (b'a,b\n1,"xx', 'csv', 'text/csv'),
                                (b'{"error":"private-fixture"}', 'ndjson', 'application/x-ndjson'),
                                (NDJSON + b'{', 'ndjson', 'application/x-ndjson'),
                                (CSV, 'csv', 'application/json'), (b'\xff', 'csv', 'text/csv')]:
            r = self.reply(body, mime, **CURSORS)
            with self.assertRaises(ApiClientError) as caught:
                self.export(fmt)
            self.assertNotIn('private-fixture', str(caught.exception))
            r.close.assert_called_once()

    def test_private_profile_preserves_exact_bytes(self):
        r = self.reply(PROFILE, PROFILE_TYPE, **{'Content-Length': str(len(PROFILE)),
                                               'Content-Disposition': 'attachment; filename="vpn.ovpn"'})
        hook = Mock()
        self.router.attach_response_hook(hook)
        with self.assertNoLogs('cloudsigma', level='DEBUG'):
            self.assertEqual(self.profile(otp='012345'), PROFILE)
        hook.assert_not_called()
        req = self.wire('GET', ROUTER + 'openvpn/profile/')
        self.assertEqual(req.headers['Accept'], PROFILE_TYPE)
        self.assertEqual(req.headers['Accept-Encoding'], 'identity')
        self.assertEqual(req.headers['OTP'], '012345')
        self.assertTrue(self.send.call_args.kwargs['stream'])
        r.close.assert_called_once()

    def test_redirects_and_http_errors_are_closed_without_body_reads(self):
        for status in (202, 206, 302, 401, 409, 503):
            r = self.reply(b'private-fixture', PROFILE_TYPE, status, Location='https://invalid.invalid/')
            r.raw.read = Mock(side_effect=AssertionError('unexpected body read'))
            with self.assertRaises(ApiClientError) as caught:
                self.profile()
            self.assertEqual(caught.exception.status_code, status)
            self.assertNotIn('private-fixture', repr(caught.exception))
            self.send.assert_called_once()
            r.close.assert_called_once()

    def test_malformed_or_truncated_profile(self):
        for body, mime, headers in [(b'', PROFILE_TYPE, {}), (b'{"error":"bad"}', PROFILE_TYPE, {}),
                                    (PROFILE, 'text/html', {}), (PROFILE, PROFILE_TYPE, {'Content-Encoding': 'gzip'}),
                                    (PROFILE, PROFILE_TYPE, {'Content-Length': 'x'}),
                                    (PROFILE[:-1], PROFILE_TYPE, {'Content-Length': str(len(PROFILE))}),
                                    (PROFILE, PROFILE_TYPE, {'Content-Length': '1'}),
                                    (PROFILE, PROFILE_TYPE, {'Content-Length': '10000000'}),
                                    (PROFILE + b'x', PROFILE_TYPE, {})]:
            r = self.reply(body, mime, **headers)
            with self.assertRaises(ApiClientError):
                self.profile()
            r.close.assert_called_once()

    def test_interrupted_stream_is_not_replayed(self):
        r = self.reply(PROFILE, PROFILE_TYPE)
        r.raw.read = Mock(side_effect=[b'client\n', requests.ConnectionError('private-fixture')])
        with self.assertRaises(ApiClientError) as caught:
            self.profile()
        self.assertNotIn('private-fixture', str(caught.exception))
        self.send.assert_called_once()
        r.close.assert_called_once()

    def test_no_anonymous_or_plaintext_download(self):
        for endpoint, login in [(ROOT, 'none'), (ROOT.replace('https:', 'http:'), 'basic')]:
            with self.assertRaises(ValueError):
                VirtualRouter(api_endpoint=endpoint, login_method=login, username='owner',
                              password='synthetic', session=self.session).download_openvpn_profile(
                                  'router-1', max_bytes=100)
        self.send.assert_not_called()

    def test_digest_challenge_is_not_buffered(self):
        router = VirtualRouter(api_endpoint=ROOT, username='owner', password='synthetic',
                               session=self.session, login_method='digest')
        challenge = self.reply(b'ignored', status=401, **{
            'WWW-Authenticate': 'Digest realm="fixture", nonce="abc", qop="auth"'})
        challenge.raw.read = Mock(side_effect=AssertionError('unexpected challenge read'))
        challenge.connection = self.session.get_adapter(ROOT)
        success = self.reply(PROFILE, PROFILE_TYPE)

        def respond(req, **kwargs):
            response = success if 'Authorization' in req.headers else challenge
            response.request = req
            return response

        self.send.side_effect = respond
        self.assertEqual(router.download_openvpn_profile('router-1', max_bytes=1024), PROFILE)
        self.assertEqual(self.send.call_count, 2)
        self.assertTrue(self.send.call_args.args[0].headers['Authorization'].startswith('Digest '))
        self.assertTrue(challenge.raw.closed)
        success.close.assert_called_once()

    def test_existing_session_cookie_is_used(self):
        login = requests.Response()
        login.status_code = 200
        login._content = b''
        login.cookies.set('csrftoken', 'csrf-fixture')
        self.session.post = Mock(return_value=login)
        self.session.cookies.set('sessionid', 'session-fixture')
        router = VirtualRouter(api_endpoint=ROOT, username='owner', password='synthetic',
                               session=self.session, login_method='session')
        self.reply(PROFILE, PROFILE_TYPE)
        self.assertEqual(router.download_openvpn_profile('router-1', max_bytes=1024), PROFILE)
        req = self.send.call_args.args[0]
        self.assertEqual(req.headers['Cookie'], 'sessionid=session-fixture')
        self.assertEqual(req.headers['X-CSRFToken'], 'csrf-fixture')
        self.assertNotIn('Authorization', req.headers)
