"""Exercise the public entrypoints with real SDK decoding, never a socket."""
import contextlib
import hashlib
import importlib.util
import io
import json
import logging
from pathlib import Path
import unittest
import unittest.mock as mock

import requests
from cloudsigma import resource


def load(name):
    path = Path(__file__).resolve().parents[1] / 'ci' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lifecycle = load('run_live_lifecycle')
route = load('run_route_probe')
smoke = load('run_live_smoke')
IDS = ('affabcde-1234-4123-8000-000000000001', 'befabcde-1234-4123-8000-000000000002')
DIGESTS = [hashlib.sha256(value.encode('ascii')).hexdigest() for value in IDS]
ENV = {'CLOUDSIGMA_QA_USERNAME': 'private-user', 'CLOUDSIGMA_QA_PASSWORD': 'private-pass',
       'CLOUDSIGMA_QA_ALLOW_MUTATIONS': 'true', 'CLOUDSIGMA_QA_SCENARIOS': 'tags,drive'}
CHECKS = ['create', 'read_created', 'update', 'read_updated', 'delete_and_confirm_absence']


def response(code, value=None, content_type='application/json; note=private-type'):
    reply = requests.Response()
    reply.status_code = code
    reply.headers.update({'Allow': 'private-allow', 'Content-Type': content_type,
                          'X-Request-ID': 'private-request', 'Location': 'private-location'})
    if value is None:
        value = {'objects': [{'private-body': IDS[0]}], 'meta': {}}
    reply._content = json.dumps(value).encode() if code != 204 else b''
    return reply


class LifecycleWire:
    """A synthetic provider for both sequential resources; no listing or retries."""

    def __init__(self, failures=None):
        self.failures = failures or {}
        self.methods = []
        self.value = None

    def __call__(self, request, **kwargs):
        method = request.method
        self.methods.append(method)
        code = self.failures.get(len(self.methods))
        if code:
            return response(code, {'error': 'private-error', 'uuid': IDS[0]})
        if method == 'POST':
            definition, = json.loads(request.body)['objects']
            self.value = dict(definition, uuid=IDS[int('size' in definition)],
                              resources=[], mounted_on=[], status='unmounted',
                              description='private-body')
            return response(201, self.value)
        if method == 'PUT':
            self.value.update(json.loads(request.body))
        if method == 'DELETE':
            self.value = None
            return response(204)
        return response(200, self.value) if self.value else response(404)


class ReceiptSafetyTests(unittest.TestCase):
    def capture(self, main, wire, expected):
        out, err = io.StringIO(), io.StringIO()
        level = logging.root.manager.disable
        logger = logging.getLogger('urllib3.connection')
        handler = logging.StreamHandler(err)
        logger.addHandler(handler)

        def send(request, **kwargs):
            # urllib3 can log malformed headers and a URL before returning.
            logger.warning('private-header %s', request.url)
            return wire(request, **kwargs)

        try:
            with mock.patch.object(requests.Session, 'send', side_effect=send), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(main(), expected)
        finally:
            logger.removeHandler(handler)
        self.assertEqual(logging.root.manager.disable, level)
        self.assertEqual(err.getvalue(), '')
        for token in (*IDS, IDS[0].upper(), 'private-', 'resource_id', 'request_id', 'content_type',
                      '"allow"', 'Traceback'):
            self.assertNotIn(token, out.getvalue())
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def run_lifecycle(self, wire, expected=1):
        return self.capture(lambda: lifecycle.main(ENV), wire, expected)

    def run_probe(self, wire, expected=0):
        with mock.patch.multiple(route, USERNAME='private-user', PASSWORD='private-pass',
                                 ENDPOINT=route.ALLOWED_ENDPOINT):
            result, = self.capture(route.main, wire, expected)
        return result

    def test_both_lifecycles_publish_only_linked_receipts(self):
        wire = LifecycleWire()
        lines = self.run_lifecycle(wire, 0)
        self.assertEqual(len(lines), 6)
        self.assertEqual(wire.methods, ['POST', 'GET', 'PUT', 'GET', 'GET', 'DELETE', 'GET'] * 2)
        for offset, scenario, digest in ((0, 'tags', DIGESTS[0]), (3, 'drive', DIGESTS[1])):
            attempt, ack, final = lines[offset:offset + 3]
            self.assertRegex(attempt['run_name'], r'^pycloudsigma-qa-[0-9a-f]{32}$')
            common = {'scenario': scenario, 'run_name': attempt['run_name']}
            self.assertEqual(attempt, dict(common, phase='create_attempt'))
            self.assertEqual(ack, dict(common, phase='create_acknowledged', resource_sha256=digest))
            self.assertEqual(final, dict(common, resource_sha256=digest, status='passed',
                                         checks=CHECKS, cleanup={'status': 'deleted',
                                                                 'absence_confirmed': True}))
        self.assertNotEqual(lines[0]['run_name'], lines[3]['run_name'])

    def test_acknowledged_failure_retains_only_digest_and_safe_status(self):
        wire = LifecycleWire({6: 500})
        attempt, ack, final = self.run_lifecycle(wire)
        self.assertNotIn('resource_sha256', attempt)
        self.assertEqual(ack['resource_sha256'], DIGESTS[0])
        self.assertEqual(final['resource_sha256'], DIGESTS[0])
        self.assertEqual(final['status'], 'failed')
        self.assertEqual(final['cleanup'], {'status': 'manual_review_required',
                                            'error_type': 'ServerError', 'status_code': 500})
        self.assertEqual(wire.methods.count('DELETE'), 1)
        self.assertEqual(final['checks'], CHECKS[:-1])

    def test_failed_update_and_failed_delete_are_both_sanitized(self):
        wire = LifecycleWire({3: 401, 5: 403})
        _, ack, final = self.run_lifecycle(wire)
        self.assertEqual(final['failure'], {'error_type': 'AuthError', 'status_code': 401})
        self.assertEqual(final['cleanup'], {'status': 'manual_review_required',
                                            'error_type': 'PermissionError', 'status_code': 403})
        self.assertEqual(final['resource_sha256'], ack['resource_sha256'])
        self.assertEqual(wire.methods, ['POST', 'GET', 'PUT', 'GET', 'DELETE'])

    def test_ambiguous_create_has_no_ack_or_digest(self):
        wire = LifecycleWire({1: 500})
        attempt, final = self.run_lifecycle(wire)
        self.assertNotIn('resource_sha256', attempt)
        self.assertNotIn('resource_sha256', final)
        self.assertEqual(final['cleanup']['status'], 'manual_review_required')
        self.assertEqual(wire.methods, ['POST'])

        def noncanonical(request, **kwargs):
            data, = json.loads(request.body)['objects']
            return response(201, dict(data, uuid=IDS[0].upper()))

        _, final = self.run_lifecycle(noncanonical)
        self.assertNotIn('resource_sha256', final)
        self.assertEqual(final['failure'], {'error_type': 'OwnershipError'})
        self.assertEqual(final['cleanup']['status'], 'manual_review_required')

    def test_pre_delete_absence_is_not_acceptance(self):
        wire = LifecycleWire({5: 404})
        _, ack, final = self.run_lifecycle(wire)
        self.assertEqual(final['status'], 'failed')
        self.assertEqual(final['cleanup'], {'status': 'absent'})
        self.assertEqual(final['checks'], CHECKS[:-1])
        self.assertEqual(final['resource_sha256'], ack['resource_sha256'])
        self.assertEqual(wire.methods, ['POST', 'GET', 'PUT', 'GET', 'GET'])

    def test_cleanup_requires_exact_positive_evidence(self):
        for result in ({'status': 'deleted'}, {'status': 'deleted', 'absence_confirmed': 1},
                       {'status': 'absent', 'absence_confirmed': True}):
            with self.subTest(result=result), mock.patch.object(lifecycle, '_cleanup',
                                                                 return_value=result):
                _, _, final = self.run_lifecycle(LifecycleWire())
                self.assertEqual(final['status'], 'failed')
                self.assertEqual(final['checks'], CHECKS[:-1])

    def test_route_success_keeps_safe_shape_only(self):
        result = self.run_probe(lambda *a, **kw: response(200))
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['failed'], 0)
        self.assertEqual(result['endpoint'], route.ALLOWED_ENDPOINT)
        self.assertEqual([(c['name'], c['path']) for c in result['checks']], list(route.ROUTES))
        for check in result['checks']:
            self.assertEqual(set(check), {'name', 'path', 'status', 'status_code',
                                          'location_present', 'shape', 'elapsed_ms'})
            self.assertEqual(check['shape'], {'type': 'dict', 'key_count': 2})
            self.assertIs(check['location_present'], True)

    def test_route_failures_never_echo_headers_or_exceptions(self):
        invalid = response(500)
        invalid._content = b'private-invalid'
        replies = iter([requests.Timeout('private-transport'), invalid,
                        response(302, content_type='text/private-type'), response(401)])

        def wire(*args, **kwargs):
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        result = self.run_probe(wire, 1)
        self.assertEqual(result['failed'], 4)
        transport, error, redirect, auth = result['checks']
        self.assertEqual(transport['error_type'], 'Timeout')
        self.assertEqual(error['shape'], {'json': 'invalid'})
        self.assertEqual(redirect['shape'], {})
        self.assertEqual(auth['status_code'], 401)

    def test_private_probe_metadata_stays_private(self):
        client = mock.Mock()
        client.get.return_value = response(200)
        with mock.patch.multiple(route, USERNAME='private-user', PASSWORD='private-pass',
                                 ENDPOINT=route.ALLOWED_ENDPOINT):
            private = route.probe(client)
        item = private['checks'][0]
        self.assertEqual(item['request_id'], 'private-request')
        self.assertEqual(item['allow'], 'private-allow')
        self.assertIn('private-type', item['shape']['content_type'])
        private['endpoint'] = 'https://private-endpoint.invalid/'
        item['path'] = private['endpoint']
        private['body'] = item['shape']['headers'] = {'value': 'private-new'}
        with mock.patch.object(route, 'probe', return_value=private):
            result = self.run_probe(None)
        self.assertNotIn('endpoint', result)
        self.assertEqual(result['checks'][0]['shape'], {'type': 'dict', 'key_count': 2})

    def test_invalid_endpoint_is_not_echoed(self):
        other = 'https://private-endpoint.invalid/'
        with mock.patch.multiple(route, USERNAME='private-user', PASSWORD='private-pass',
                                 ENDPOINT=other):
            self.capture(route.main, None, 1)
        self.capture(lambda: lifecycle.main(dict(ENV, CLOUDSIGMA_QA_ENDPOINT=other)), None, 2)

    def test_smoke_suppresses_library_warnings_and_exception_bodies(self):
        with mock.patch.multiple(smoke, USERNAME='private-user', PASSWORD='private-pass',
                                 ENDPOINT='https://private-endpoint.invalid/'):
            for code, expected in ((200, 0), (401, 1)):
                result, = self.capture(smoke.main, lambda *a, **kw: response(code), expected)
                self.assertEqual(result['failed'], 5 * expected)
                self.assertEqual(result['passed'], 5 * (1 - expected))

    def test_unexpected_setup_exception_has_no_traceback(self):
        with mock.patch.object(resource, 'Tags', side_effect=ValueError('private-setup')):
            final, = self.run_lifecycle(None)
        self.assertEqual(final['error_type'], 'RunnerError')
        with mock.patch.object(route, 'probe', side_effect=ValueError('private-probe')):
            result = self.run_probe(None, 1)
        self.assertEqual(result['error_type'], 'ProbeError')
