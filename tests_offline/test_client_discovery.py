"""Synthetic requests only; no provider credentials or service assumptions."""
import json
import unittest
from urllib.parse import parse_qs, urlsplit

import requests
from cloudsigma import errors
from cloudsigma.resource import Accounts, Server


ROOT = 'https://fixture.invalid/api/2.0/'


def page(offset, items, total=3):
    return {'meta': {'offset': offset, 'limit': 1, 'total_count': total,
                     'next': 'https://elsewhere.invalid/?offset=99'}, 'objects': items}


class Wire(requests.adapters.BaseAdapter):
    def __init__(self):
        self.calls = []
        self.replies = []

    def send(self, request, **kwargs):
        self.calls.append(request)
        status, body, headers = self.replies.pop(0)
        response = requests.Response()
        response.request = request
        response.status_code = status
        response.headers.update({'X-Request-ID': 'synthetic', **headers})
        response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return response

    def close(self):
        pass


class ClientTests(unittest.TestCase):
    def setUp(self):
        session = requests.Session()
        self.addCleanup(session.close)
        self.wire = Wire()
        for scheme in ('https://', 'http://'):
            session.mount(scheme, self.wire)
        config = dict(api_endpoint=ROOT, username='service', password='synthetic',
                      login_method='basic', session=session, retry_attempts=3,
                      request_log_level='INFO')
        self.server = Server(**config)
        self.accounts = Accounts(**config)

    def reply(self, body=b'', status=200, **headers):
        self.wire.replies.append((status, body, headers))

    def test_lazy_capped_detail_and_hostile_links(self):
        filters = {'tag': ['a', 'b']}
        first = page(1, [{'uuid': 'a'}])
        self.reply(first)
        self.reply(page(2, [{'uuid': 'b'}]))
        pages = self.server.iter_pages(filters, offset=1, limit=20, detail=True)
        self.assertFalse(self.wire.calls)
        self.assertEqual(next(pages), first)
        self.assertEqual(len(self.wire.calls), 1)
        self.assertEqual(list(pages), [page(2, [{'uuid': 'b'}])])
        for i, request in enumerate(self.wire.calls, 1):
            self.assertEqual(request.method, 'GET')
            self.assertEqual(request.url.split('?')[0], ROOT + 'servers/detail/')
            self.assertEqual(parse_qs(urlsplit(request.url).query),
                             {'tag': ['a', 'b'], 'limit': ['20'], 'offset': [str(i)]})
        self.assertEqual(filters, {'tag': ['a', 'b']})

    def test_items_and_empty_collection(self):
        self.reply(page(0, [1], 2))
        self.reply(page(1, [2], 2))
        self.assertEqual(list(self.server.iter_items()), [1, 2])
        self.reply(page(0, [], 0))
        self.assertEqual(list(self.server.iter_items()), [])

    def test_invalid_bounds_before_dispatch(self):
        for args in ({'limit': 0}, {'offset': -1}, {'max_pages': True},
                     {'query_params': {'limit': 0}}):
            with self.assertRaises(ValueError):
                next(self.server.iter_pages(**args))
        self.assertFalse(self.wire.calls)

    def test_malformed_and_stalled_pages(self):
        for body in ({}, page(0, []), page(1, [1]), page(0, [1, 2]), page(0, [1], True)):
            self.reply(body)
            with self.assertRaises(errors.ApiClientError):
                next(self.server.iter_pages(limit=1))

    def test_overfull_page_rejected_before_first_item(self):
        for offset, items, total in [(0, [1], 0), (3, [1, 2], 4), (5, [1], 4)]:
            with self.subTest(offset=offset):
                self.reply(page(offset, items, total))
                with self.assertRaisesRegex(errors.ApiClientError, 'total_count'):
                    next(self.server.iter_items(offset=offset))

    def test_empty_page_past_end_is_valid(self):
        end = page(5, [], 3)
        self.reply(end)
        self.assertEqual(list(self.server.iter_pages(offset=5)), [end])
        self.assertEqual(len(self.wire.calls), 1)

    def test_cycle_is_not_yielded(self):
        for i, value in enumerate(('a', 'b', 'a')):
            self.reply(page(i, [value]))
        stream = self.server.iter_items()
        self.assertEqual([next(stream), next(stream)], ['a', 'b'])
        with self.assertRaisesRegex(errors.ApiClientError, 'repeated'):
            next(stream)

    def test_page_budget_never_makes_extra_request(self):
        self.reply(page(0, [1]))
        with self.assertRaisesRegex(errors.ApiClientError, 'limit'):
            list(self.server.iter_pages(max_pages=1))
        self.assertEqual(len(self.wire.calls), 1)

    def test_service_check_preserves_json_and_empty_ack(self):
        for payload in (b'', {'objects': [{'uuid': 'a'}]}, 'a'):
            self.reply(payload)
            with self.assertLogs('cloudsigma.generic', 'INFO') as logs:
                result = self.accounts.check_login_with_return_uuid('sample', 'private-value')
            self.assertNotIn('private-value', str(logs.output))
            self.assertEqual(result, None if payload == b'' else payload)
            request = self.wire.calls[-1]
            self.assertEqual(request.method, 'POST')
            self.assertEqual(request.url, ROOT + 'accounts/action/?do=check_login_with_return_uuid')
            self.assertEqual(json.loads(request.body), {'username': 'sample', 'password': 'private-value'})
            self.assertEqual(request.headers['Authorization'], 'Basic c2VydmljZTpzeW50aGV0aWM=')

    def test_service_error_redacted_and_not_retried(self):
        self.reply(b'private-value', 503)
        with self.assertRaises(errors.ServerError) as caught:
            self.accounts.check_login_with_return_uuid('sample', 'private-value')
        self.assertNotIn('private-value', str(caught.exception))
        self.assertEqual(caught.exception.request_id, 'synthetic')
        self.assertEqual(len(self.wire.calls), 1)

    def test_service_401_keeps_only_safe_diagnostics(self):
        for header, expected in [('service-401', 'service-401'), ('echo-private-value', None),
                                 ('unsafe\nheader', None)]:
            with self.subTest(header=header):
                self.reply(b'echo private-value', 401, **{'X-Request-ID': header})
                with self.assertRaises(errors.AuthError) as caught:
                    self.accounts.check_login_with_return_uuid('sample', 'private-value')
                error = caught.exception
                self.assertEqual(error.args, ('service login check failed', 401, ''))
                self.assertEqual(error.response_request_id, expected)
                self.assertFalse(hasattr(error, 'response_body'))
                self.assertIsNone(error.__context__)
                self.assertNotIn('private-value', repr(vars(error)))
        self.assertEqual(len(self.wire.calls), 3)

    def test_authenticated_options_header_and_body(self):
        self.reply(b'GET,PUT,DELETE,POST\n')
        self.assertEqual(self.server.options(), ('GET', 'PUT', 'DELETE', 'POST'))
        self.reply(b'ignored', Allow='GET, OPTIONS')
        self.assertEqual(self.server.options(), ('GET', 'OPTIONS'))
        self.reply(status=204, Allow='GET')
        self.assertEqual(self.server.options(), ('GET',))
        for request in self.wire.calls:
            self.assertEqual((request.method, request.url), ('OPTIONS', ROOT + 'servers/'))
            self.assertIn('Authorization', request.headers)
            self.assertIsNone(request.body)

    def test_options_refuses_foreign_origin_redirect_and_bad_methods(self):
        with self.assertRaises(errors.ApiClientError):
            self.server.c.options('https://elsewhere.invalid/')
        self.assertFalse(self.wire.calls)
        self.reply(status=302, Location='https://elsewhere.invalid/')
        self.reply(b'<html>')
        for _ in range(2):
            with self.assertRaises(errors.ApiClientError):
                self.server.options()
        self.assertEqual(len(self.wire.calls), 2)

    def test_async_empty_and_json_one_shot(self):
        for status in (202, 204):
            self.reply(status=status)
            self.assertIsNone(self.server.c.delete('servers/id/'))
            self.assertEqual(self.server.c.resp.status_code, status)
        self.reply({'job': 'pending'}, 202)
        self.assertEqual(self.server.c.post('servers/', {}), {'job': 'pending'})
        self.reply(status=503)
        with self.assertRaises(errors.ServerError):
            self.server.c.put('servers/id/', {})
        self.assertEqual([r.method for r in self.wire.calls], ['DELETE', 'DELETE', 'POST', 'PUT'])

    def test_decode_error_type_and_diagnostics(self):
        for status, body in ((200, b''), (201, b''), (202, b' '), (202, b'{')):
            self.reply(body, status)
            with self.assertRaises(requests.exceptions.JSONDecodeError) as caught:
                self.server.c.post('servers/', {})
            self.assertEqual(caught.exception.status_code, status)
            self.assertEqual(caught.exception.request_id, 'synthetic')
