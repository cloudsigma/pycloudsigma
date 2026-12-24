"""Real Requests response dispatch and installed SDK; no provider or sockets."""
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import unittest
import unittest.mock as mock

import requests

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('legacy', ROOT / 'ci/run_live_lifecycle.py')
legacy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(legacy)
OWNER = 'bfea2213-7045-4e52-86e8-e742367abbba'
OTHER = '982934b6-f7a0-4504-95cd-f17dbaf7613c'
KEY = '18487352-512e-4ab4-bb08-54491d77376b'
DIGEST = hashlib.sha256(KEY.encode()).hexdigest()
CASES = ('tags', 'drive')
METHODS = ['POST', 'GET', 'PUT', 'GET', 'GET', 'DELETE', 'GET']
ABSENT = {'error_type': 'notexist', 'error_point': None, 'error_message': 'private-missing'}


def encode(obj):
    return json.dumps(obj, separators=(',', ':')).encode()


def fixture(kind):
    blocks = json.loads((ROOT / 'api_contract/sources' / f'{kind}.json').read_text())['blocks']
    return next(b['fixture_payload']['objects'][0] for b in blocks
                if b['anchor'] == 'creating' and b.get('status_code') == 201)


class Wire:
    """A real prepared request comes in; return an unconsumed adapter response."""
    def __init__(self, case, change):
        self.kind = 'drives' if case == 'drive' else 'tags'
        self.change = change
        self.methods = []
        self.options = []
        self.paths = []
        self.read_sizes = []
        self.deleted = False
        self.value = fixture(self.kind)
        self.value.update(uuid=KEY, owner={'uuid': OWNER, 'resource_uri': f'/api/2.0/user/{OWNER}/'},
                          resource_uri=f'/api/2.0/{self.kind}/{KEY}/')

    def send(self, request, **options):
        self.methods.append(request.method)
        self.paths.append(request.url)
        self.options.append((options['stream'], options['timeout'], options['verify'],
                             bool(options['proxies']), request.headers.get('Accept-Encoding')))
        code = 200
        if request.method == 'POST':
            definition, = json.loads(request.body)['objects']
            self.value.update(definition)
            self.original = self.value['name']
            code, value = 201, {'objects': [copy.deepcopy(self.value)]}
            if self.kind == 'drives':
                self.value['status'] = 'unmounted'
        elif request.method == 'DELETE':
            self.deleted = True
            code, value = 204, b''
        elif self.deleted:
            code, value = 404, [ABSENT.copy()]
        else:
            if request.method == 'PUT':
                self.value.update(json.loads(request.body))
            value = copy.deepcopy(self.value)
        response = requests.Response()
        response.request, response.url = request, request.url
        response.status_code = code
        response.headers['Content-Type'] = 'application/json; charset=UTF-8'
        value = self.change(len(self.methods), response, value, self)
        data = value if isinstance(value, bytes) else encode(value)
        stream = io.BytesIO(data)

        def read(amount=-1, **kwargs):
            self.read_sizes.append(amount)
            return io.BytesIO.read(stream, amount)

        stream.read = read
        response.raw = stream
        return response


class LegacyWireTests(unittest.TestCase):
    def exercise(self, case, change=lambda n, r, v, w: v, *, success=False):
        wire = Wire(case, change)
        env = {'CLOUDSIGMA_QA_USERNAME': 'private-user', 'CLOUDSIGMA_QA_PASSWORD': 'private-pass',
               'CLOUDSIGMA_QA_ALLOW_MUTATIONS': 'true', 'CLOUDSIGMA_QA_SCENARIOS': case}
        output, errors = io.StringIO(), io.StringIO()
        # Keep normal runner argument defaults; do not sleep in polling tests.
        real = legacy.run_scenario
        with mock.patch.object(requests.adapters.HTTPAdapter, 'send', side_effect=wire.send), \
                mock.patch.object(legacy, 'run_scenario',
                                  side_effect=lambda *a, **kw: real(*a, **kw, sleep=lambda _: None)), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = legacy.main(env)
        self.assertEqual(errors.getvalue(), '')
        for token in (OWNER, OTHER, KEY, 'private-', 'resource_id', 'Traceback'):
            self.assertNotIn(token, output.getvalue())
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        final = rows[-1]
        self.assertEqual(code, 0 if success else 1)
        self.assertEqual(final['status'], 'passed' if success else 'failed')
        self.assertEqual(rows[0]['phase'], 'create_attempt')
        if len(rows) == 3:
            self.assertEqual(rows[1]['resource_sha256'], DIGEST)
            self.assertEqual(final['resource_sha256'], DIGEST)
        else:
            self.assertNotIn('resource_sha256', final)
        for method in ('POST', 'PUT', 'DELETE'):
            self.assertLessEqual(wire.methods.count(method), 1)
        self.assertTrue(all(opt == (True, (5, 10), True, False, 'identity') for opt in wire.options))
        base = legacy.ENDPOINT + wire.kind + '/'
        self.assertTrue(all(url == (base if method == 'POST' else base + KEY + '/')
                            for method, url in zip(wire.methods, wire.paths)))
        self.assertTrue(all(0 < size <= legacy.MAX_BYTES + 1 for size in wire.read_sizes))
        if success:
            self.assertEqual(final['cleanup'], {'status': 'deleted', 'absence_confirmed': True})
            self.assertEqual(final['checks'][-1], 'delete_and_confirm_absence')
        return wire.methods, final

    def rejected(self, case, at, alter, *, status=None, headers=None):
        def change(n, response, value, wire):
            if n != at:
                return value
            if status is not None:
                response.status_code = status
            response.headers.update(headers or {})
            return alter(value, wire)

        calls, final = self.exercise(case, change)
        self.assertEqual(calls, METHODS[:at])
        self.assertEqual(calls.count('DELETE'), int(at >= 6))
        self.assertEqual(final['cleanup']['status'], 'manual_review_required')
        self.assertNotIn('delete_and_confirm_absence', final['checks'])
        if at > 1:
            self.assertEqual(final['resource_sha256'], DIGEST)
        return final

    def test_pinned_singleton_ack_and_detail_with_documented_notexist(self):
        for case in CASES:
            with self.subTest(case=case):
                calls, _ = self.exercise(case, success=True)
                self.assertEqual(calls, METHODS)

    def test_reject_mixed_ack_malformed_envelopes_and_wrong_status(self):
        for case in CASES:
            for i, alter in enumerate((lambda v, w: dict(v, errors=[ABSENT]),
                                       lambda v, w: dict(v, owner={'uuid': OTHER}),
                                       lambda v, w: {'objects': v['objects'][0]},
                                       lambda v, w: {'objects': v['objects'] * 2},
                                       lambda v, w: {'objects': []},
                                       lambda v, w: dict(w.value, name='private-unrelated'),
                                       lambda v, w: b'{"objects":[')):
                with self.subTest(case=case, variant=i):
                    final = self.rejected(case, 1, alter)
                    self.assertNotIn('resource_sha256', final)
            for code in (200, 202, 204, 302):
                with self.subTest(case=case, code=code):
                    self.rejected(case, 1, lambda v, w: v, status=code)

    def test_duplicate_keys_before_sdk_unwrap_at_every_position(self):
        for case in CASES:
            field = 'resources' if case == 'tags' else 'mounted_on'
            for at in (1, 2, 3, 4, 5):
                for key in (field, 'owner', 'uuid'):
                    with self.subTest(case=case, at=at, key=key):
                        def duplicate(v, w):
                            token = encode(key) + b':'
                            return encode(v).replace(token, token + b'[1],' + token, 1)
                        self.rejected(case, at, duplicate)

    def test_owner_uri_identity_and_isolation_conflicts_stick_through_finally(self):
        for case in CASES:
            field = 'resources' if case == 'tags' else 'mounted_on'
            for at in (2, 3, 4, 5):
                for i, alter in enumerate((lambda v, w: dict(v, owner={'uuid': OTHER}),
                                           lambda v, w: dict(v, owner=None),
                                           lambda v, w: dict(v, owner_uuid=OTHER),
                                           lambda v, w: {k: x for k, x in v.items() if k != 'owner'},
                                           lambda v, w: dict(v, owner=dict(v['owner'], resource_uri='/')),
                                           lambda v, w: dict(v, uuid=OTHER),
                                           lambda v, w: dict(v, resource_uri='/'),
                                           lambda v, w: dict(v, name='private-foreign'),
                                           lambda v, w: dict(v, **{field: [OTHER]}),
                                           lambda v, w: {k: x for k, x in v.items() if k != field},
                                           lambda v, w: dict(v, grantees=[OTHER]))):
                    with self.subTest(case=case, at=at, variant=i):
                        self.rejected(case, at, alter)

    def test_mixed_errors_and_non_singleton_detail_never_mutate_again(self):
        for case in CASES:
            for at in (2, 3, 4, 5):
                for i, alter in enumerate((lambda v, w: {'objects': [v], 'errors': [ABSENT]},
                                           lambda v, w: {'objects': [v, v]},
                                           lambda v, w: dict(v, error_point=None),
                                           lambda v, w: dict(v, meta={'error_type': 'permission'}),
                                           lambda v, w: dict(v, status=' FAILED '),
                                           lambda v, w: dict(v, success=False))):
                    with self.subTest(case=case, at=at, variant=i):
                        self.rejected(case, at, alter)

    def test_wrong_put_status_or_old_name_never_grants_cleanup(self):
        for case in CASES:
            self.rejected(case, 3, lambda v, w: dict(v, name=w.original))
            self.rejected(case, 5, lambda v, w: dict(v, name=w.original))
            for code in (201, 202, 204):
                with self.subTest(case=case, code=code):
                    self.rejected(case, 3, lambda v, w: v, status=code)

    def test_drive_unsafe_projection_at_ack_and_before_each_write(self):
        for at in (1, 2, 3, 4, 5):
            self.rejected('drive', at, lambda v, w: dict(w.value, status='deleting'))
            for fields in ({'status': 'mounted'}, {'mounted_on': [OTHER]}, {'snapshots': [OTHER]},
                           {'remote_snapshots': [OTHER]}, {'tags': [OTHER]}, {'media': 'cdrom'},
                           {'size': 2}, {'size': float(legacy.DRIVE_SIZE)}, {'backup_scheduler': {}}):
                with self.subTest(at=at, field=next(iter(fields))):
                    self.rejected('drive', at, lambda v, w: dict(w.value, **fields))

    def test_strict_bounded_json_for_errors_redirects_and_success(self):
        for case in CASES:
            for at in (1, 2, 3, 5, 7):
                for extra in (b'NaN', b'Infinity', b'1e999', b'"\xff"', b'{"a":1,"a":2}'):
                    with self.subTest(case=case, at=at, variant=extra[:1]):
                        def invalid(v, w):
                            return encode(v).replace(b'{', b'{"extra":' + extra + b',', 1)
                        self.rejected(case, at, invalid)
            for code in (200, 302, 404, 500):
                with self.subTest(case=case, code=code):
                    self.rejected(case, 2, lambda v, w: b' ' * (legacy.MAX_BYTES + 1), status=code)

    def test_delete_requires_empty_204_without_conflicting_headers(self):
        for case in CASES:
            for code, body in ((200, {'error': 'private-error'}), (200, {}), (202, b''),
                               (204, b' '), (204, b'{}'), (404, ABSENT), (503, b'')):
                with self.subTest(case=case, code=code):
                    self.rejected(case, 6, lambda v, w: body, status=code)
            for headers in ({'Content-Length': '1'}, {'Location': 'private-redirect'},
                            {'Transfer-Encoding': 'chunked'}, {'Retry-After': '1'}):
                with self.subTest(case=case, header=next(iter(headers))):
                    self.rejected(case, 6, lambda v, w: v, headers=headers)

    def test_404_rejects_permission_backend_malformed_and_extant_objects(self):
        for case in CASES:
            for at in (2, 4, 5, 7):
                for category in ('permission', 'backend', 'validation', 'unknown', None):
                    error = dict(ABSENT, error_type=category)
                    for body in (error, [error], {'errors': [error]}, [ABSENT, error],
                                 dict(ABSENT, error_point={'nested': error})):
                        with self.subTest(case=case, at=at, category=category):
                            self.rejected(case, at, lambda v, w: body, status=404)
                for i, body in enumerate(([], None, 'missing', {'success': True}, {'objects': []},
                                          b'{', b'\xff', {'owner': {}}, dict(ABSENT, uuid=KEY),
                                          b'{"error_type":"backend","error_type":"notexist"}')):
                    with self.subTest(case=case, at=at, body=i):
                        self.rejected(case, at, lambda v, w: body, status=404)
                self.rejected(case, at, lambda v, w: w.value, status=404)

    def test_contradictory_response_headers_never_prove_absence(self):
        for case in CASES:
            for headers in ({'Content-Type': 'text/html'}, {'X-RateLimit-Remaining': '0'}, {'Content-Length': '0'},
                            {'Content-Length': '5, 5'}, {'Content-Type': 'application/json;charset=latin1'},
                            {'Location': '/'}, {'Content-Location': '/'}, {'WWW-Authenticate': 'Basic'},
                            {'Content-Encoding': 'gzip'}, {'Content-Range': 'bytes 0-1/10'},
                            {'Transfer-Encoding': 'chunked', 'Content-Length': '0'}):
                with self.subTest(case=case, header=next(iter(headers))):
                    self.rejected(case, 7, lambda v, w: v, headers=headers)

    def test_predelete_404_is_not_deletion_credit(self):
        for case in CASES:
            def missing(n, response, v, w):
                if n == 5:
                    response.status_code = 404
                    return [ABSENT]
                return v
            calls, final = self.exercise(case, missing)
            self.assertEqual(calls, METHODS[:5])
            self.assertEqual(final['cleanup'], {'status': 'absent'})
            self.assertNotIn('delete_and_confirm_absence', final['checks'])

    def test_partial_ack_delayed_visibility_and_late_absence_no_replay(self):
        for case in CASES:
            for absent in (b'', {}, ABSENT, [ABSENT], {'errors': [ABSENT]}, {'error': 'Not Found'}):
                def lag(n, response, v, w):
                    if n == 1:
                        return {k: w.value[k] for k in ('name', 'uuid', 'owner')}
                    if n == 2:
                        response.status_code = 404
                        return absent
                    if n == 5:
                        return dict(v, name=w.original)
                    if n == 9:
                        response.status_code = 200
                        return w.value
                    return absent if response.status_code == 404 else v
                with self.subTest(case=case, shape=type(absent).__name__):
                    calls, _ = self.exercise(case, lag, success=True)
                    self.assertEqual(calls, ['POST', 'GET', 'GET', 'PUT', 'GET', 'GET',
                                             'GET', 'DELETE', 'GET', 'GET'])

    def test_delayed_drive_cleanup_requires_fresh_unmounted_read(self):
        for perpetual in (False, True):
            def slow(n, response, v, w):
                if n == 5 or (perpetual and n > 5):
                    return dict(v, status='creating')
                return v
            calls, final = self.exercise('drive', slow, success=not perpetual)
            if perpetual:
                self.assertEqual(calls, METHODS[:4] + ['GET'] * legacy.POLL_ATTEMPTS)
                self.assertEqual(final['cleanup']['status'], 'manual_review_required')
            else:
                self.assertEqual(calls, METHODS[:5] + ['GET', 'DELETE', 'GET'])

    def test_bounded_late_deletion_or_contradiction_after_first_poll(self):
        for case in CASES:
            for conflict in (False, True):
                def late(n, response, v, w):
                    if n >= 7:
                        response.status_code = 200
                        return dict(w.value, owner={'uuid': OTHER}) if conflict and n == 8 else w.value
                    return v
                calls, final = self.exercise(case, late)
                self.assertEqual(calls, METHODS[:6] + ['GET'] * (2 if conflict else legacy.POLL_ATTEMPTS))
                self.assertEqual(calls.count('DELETE'), 1)
                self.assertEqual(final['cleanup']['status'], 'manual_review_required')
                self.assertNotIn('delete_and_confirm_absence', final['checks'])

    def test_unknown_writes_no_replay_and_failed_update_safe_cleanup(self):
        for case in CASES:
            for at in (1, 3, 6, 7):
                def lost(n, response, v, w):
                    if n == at:
                        raise requests.Timeout('private-timeout')
                    return v
                calls, final = self.exercise(case, lost)
                expected = METHODS[:at] if at != 3 else METHODS[:3] + ['GET', 'DELETE', 'GET']
                self.assertEqual(calls, expected)
                self.assertEqual(calls.count('DELETE'), int(at != 1))
                self.assertEqual(final['cleanup']['status'], 'deleted' if at == 3 else 'manual_review_required')

    def test_failed_update_followed_by_conflicting_cleanup_never_deletes(self):
        for case in CASES:
            def lost(n, response, v, w):
                if n == 3:
                    raise requests.Timeout('private-timeout')
                if n == 4:
                    return dict(v, owner={'uuid': OTHER})
                return v
            calls, final = self.exercise(case, lost)
            self.assertEqual(calls, METHODS[:4])
            self.assertEqual(final['failure']['error_type'], 'Timeout')
            self.assertEqual(final['cleanup']['status'], 'manual_review_required')

    def test_inconsistent_success_headers_and_valid_created_location(self):
        for case in CASES:
            for at in (1, 2, 3, 4, 5):
                for headers in ({'Location': '/private-foreign'}, {'Content-Location': '/'},
                                {'Content-Range': 'bytes 0-1/10'}, {'WWW-Authenticate': 'Basic'},
                                {'Retry-After': '5'}, {'X-RateLimit-Remaining': '0'}):
                    with self.subTest(case=case, at=at, header=next(iter(headers))):
                        self.rejected(case, at, lambda v, w: v, headers=headers)

            def created(n, response, v, w):
                if n == 1:
                    response.headers['Location'] = legacy.ENDPOINT + w.kind + '/' + KEY + '/'
                return v
            calls, _ = self.exercise(case, created, success=True)
            self.assertEqual(calls, METHODS)

    def test_transport_404_is_not_a_fresh_sdk_absence_response(self):
        for case in CASES:
            def lost(n, response, v, w):
                if n == 7:
                    err = requests.Timeout('private-timeout')
                    err.status_code = 404
                    raise err
                return v
            calls, final = self.exercise(case, lost)
            self.assertEqual(calls, METHODS)
            self.assertEqual(final['cleanup']['status'], 'manual_review_required')
            self.assertNotIn('delete_and_confirm_absence', final['checks'])

    def test_failed_update_and_read_with_resource_evidence_forbid_cleanup(self):
        for case in CASES:
            for at in (2, 3, 4):
                for i, alter in enumerate((lambda v, w: {'errors': [ABSENT], 'objects': [w.value]},
                                           lambda v, w: {'error': {'owner': {'uuid': OTHER}}},
                                           lambda v, w: b'{"a":{},"a":{}}',
                                           lambda v, w: b'{"error":NaN}')):
                    with self.subTest(case=case, at=at, variant=i):
                        self.rejected(case, at, alter, status=500)

            def failed(n, response, v, w):
                if n == 3:
                    response.status_code = 500
                    return [dict(ABSENT, error_type='backend')]
                return v
            calls, final = self.exercise(case, failed)
            self.assertEqual(calls, METHODS[:3] + ['GET', 'DELETE', 'GET'])
            self.assertEqual(final['failure'], {'error_type': 'ServerError', 'status_code': 500})
            self.assertEqual(final['cleanup']['status'], 'deleted')

    def test_acknowledged_conflict_keeps_private_id_but_confers_no_custody(self):
        from cloudsigma import resource
        for case in CASES:
            def conflict(n, response, v, w):
                return dict(w.value, owner={'uuid': OTHER, 'resource_uri': '/private-wrong/'})
            wire = Wire(case, conflict)
            factory = resource.Tags if case == 'tags' else resource.Drive
            with requests.Session() as session, \
                    mock.patch.object(requests.adapters.HTTPAdapter, 'send', side_effect=wire.send):
                session.stream = True
                session.headers['Accept-Encoding'] = 'identity'
                client = factory(api_endpoint=legacy.ENDPOINT, username='private-user',
                                 password='private-pass', session=session, login_method='basic')
                client.attach_response_hook(legacy._wire)
                events = []
                result = legacy.run_scenario(client, case, emit=events.append)
            self.assertEqual(wire.methods, ['POST'])
            self.assertEqual(result['resource_id'], KEY)
            self.assertEqual(events[1]['resource_id'], KEY)
            self.assertEqual(result['status'], 'failed')
            self.assertEqual(result['cleanup']['status'], 'manual_review_required')

    def test_real_dispatch_two_triplets_or_stop_before_second_post(self):
        for conflict in ('tag', 'drive', None):
            def tag(n, response, v, w):
                return dict(v, owner={'uuid': OTHER}) if conflict == 'tag' and n == 5 else v
            tags = Wire('tags', tag)
            drive = Wire('drive', lambda n, r, v, w: v)
            drive.value.update(uuid=OTHER, resource_uri=f'/api/2.0/drives/{OTHER}/')
            if conflict == 'drive':
                drive.value['owner'] = {'uuid': KEY}

            def send(request, **options):
                wire = tags if '/tags/' in request.url else drive
                return wire.send(request, **options)

            output = io.StringIO()
            env = {'CLOUDSIGMA_QA_USERNAME': 'private-user', 'CLOUDSIGMA_QA_PASSWORD': 'private-pass',
                   'CLOUDSIGMA_QA_ALLOW_MUTATIONS': 'true', 'CLOUDSIGMA_QA_SCENARIOS': 'tags,drive'}
            with mock.patch.object(requests.adapters.HTTPAdapter, 'send', side_effect=send), \
                    contextlib.redirect_stdout(output):
                code = legacy.main(env)
            self.assertEqual(code, int(bool(conflict)))
            self.assertEqual(tags.methods, METHODS[:5] if conflict == 'tag' else METHODS)
            self.assertEqual(drive.methods, {'tag': [], 'drive': ['POST'], None: METHODS}[conflict])
            for token in (OWNER, OTHER, KEY, 'private-', 'resource_id'):
                self.assertNotIn(token, output.getvalue())
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(len(rows), 3 if conflict == 'tag' else 6)
            self.assertEqual(rows[2]['resource_sha256'], DIGEST)
            if not conflict:
                self.assertEqual(rows[5]['resource_sha256'], hashlib.sha256(OTHER.encode()).hexdigest())
                self.assertEqual([row['status'] for row in rows[2::3]], ['passed', 'passed'])
