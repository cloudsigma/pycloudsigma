import json
from unittest import TestCase
from unittest.mock import patch
import requests
from cloudsigma import errors
from cloudsigma.generic import GenericClient
from cloudsigma.retry import retry_after


class FakeSession:
    trust_env = False
    def __init__(self, outcomes): self.outcomes, self.calls = list(outcomes), []
    def get(self, url, **kwargs):
        self.calls.append(kwargs)
        item = self.outcomes.pop(0)
        if isinstance(item, Exception): raise item
        return item
    def post(self, url, **kwargs):
        self.calls.append(kwargs)
        item = self.outcomes.pop(0)
        if isinstance(item, Exception): raise item
        return item


def response(status, payload=None, retry_after_value=None):
    r = requests.Response(); r.status_code = status; r._content = json.dumps(payload or {}).encode()
    r.headers['X-REQUEST-ID'] = 'fixture'
    if retry_after_value is not None: r.headers['Retry-After'] = retry_after_value
    return r


class TransportRetryTests(TestCase):
    def client(self, session, **kw):
        return GenericClient('https://fixture.invalid/api/2.0/', 'u', 'p', session=session,
                             login_method='basic', **kw)

    def test_opt_in_retry_status_and_retry_after(self):
        s = FakeSession([response(503, retry_after_value='1'), response(200, {'objects': []})])
        c = self.client(s, retry_attempts=3, retry_time_budget=5)
        with patch('cloudsigma.generic.time.sleep') as sleep:
            self.assertEqual(c.get('/servers/'), [])
        self.assertEqual(len(s.calls), 2)
        self.assertEqual(sleep.call_args.args, (1.0,))
        self.assertLessEqual(s.calls[0]['timeout'], 5)

    def test_default_one_attempt_and_write_never_retried(self):
        s = FakeSession([response(503)])
        c = self.client(s)
        with self.assertRaises(errors.ServerError): c.get('/servers/')
        self.assertEqual(len(s.calls), 1)
        s = FakeSession([requests.Timeout('uncertain')])
        c = self.client(s, retry_attempts=3)
        with self.assertRaises(requests.Timeout): c.post('/servers/', {})
        self.assertEqual(len(s.calls), 1)

    def test_connect_timeout_retry_and_exhaustion(self):
        s = FakeSession([requests.ConnectTimeout('connect'), response(200, {'objects': []})])
        c = self.client(s, retry_attempts=2)
        with patch('cloudsigma.generic.time.sleep'):
            self.assertEqual(c.get('/servers/'), [])
        self.assertEqual(len(s.calls), 2)

    def test_connection_error_and_read_timeout_are_not_replayed(self):
        for error in (requests.ConnectionError('uncertain'), requests.ReadTimeout('read')):
            s = FakeSession([error])
            c = self.client(s, retry_attempts=3)
            with self.subTest(error=type(error)), self.assertRaises(type(error)):
                c.get('/servers/')
            self.assertEqual(len(s.calls), 1)

    def test_retry_after_parsing_and_no_auth_config(self):
        self.assertEqual(retry_after('3'), 3)
        self.assertIsNone(retry_after('invalid'))
        s = FakeSession([response(200, {'objects': []})])
        c = GenericClient('https://fixture.invalid/api/2.0/', login_method='none', session=s)
        self.assertEqual(c.get('/servers/'), [])
        with self.assertRaisesRegex(ValueError, 'username and password'):
            GenericClient('https://fixture.invalid/api/2.0/', login_method='basic', session=s)

    def test_explicit_values_override_config(self):
        with patch('cloudsigma.generic.config', {'username': 'configured', 'password': 'configured',
                                                  'api_endpoint': 'https://other.invalid/api/2.0/'}):
            c = GenericClient('https://fixture.invalid/api/2.0/', '', '', login_method='none',
                              session=FakeSession([]))
        self.assertEqual(c.api_endpoint, 'https://fixture.invalid/api/2.0/')
        self.assertEqual(c.username, '')
        self.assertEqual(c.password, '')

    def test_retry_after_never_shortened(self):
        for hint, budget in [('11', 30), ('4', 4), ('Thu, 01 Jan 1970 00:01:00 GMT', 90)]:
            s = FakeSession([response(429, retry_after_value=hint)])
            c = self.client(s, retry_attempts=2, retry_time_budget=budget)
            with self.subTest(hint=hint), patch('cloudsigma.retry.time.time', return_value=0), \
                    patch('cloudsigma.generic.time.sleep') as sleep:
                with self.assertRaises(errors.ClientError) as caught:
                    c.get_raw('/servers/')
                self.assertEqual(caught.exception.status_code, 429)
                sleep.assert_not_called()
                self.assertEqual(len(s.calls), 1)

    def test_explicit_otp_never_replayed(self):
        for method in ('get', 'get_raw'):
            s = FakeSession([response(502)])
            c = self.client(s, retry_attempts=3)
            with self.subTest(method=method), self.assertRaises(errors.ServerError):
                getattr(c, method)('/servers/', otp='123456')
            self.assertEqual(len(s.calls), 1)

    def test_default_timeout_is_not_clipped(self):
        s = FakeSession([response(200)])
        self.client(s, timeout=(45, 60)).get('/servers/')
        self.assertEqual(s.calls[0]['timeout'], (45, 60))

    def test_budget_checked_again_after_sleep(self):
        s = FakeSession([response(504, retry_after_value='1')])
        c = self.client(s, retry_attempts=2, retry_time_budget=3, timeout=(1, 10))
        with patch('cloudsigma.generic.time.monotonic', side_effect=[0, 0, 1, 3]), \
                patch('cloudsigma.generic.time.sleep'), self.assertRaises(requests.Timeout):
            c.get('/servers/')
        self.assertEqual(len(s.calls), 1)
        self.assertEqual(s.calls[0]['timeout'], (1, 3))
