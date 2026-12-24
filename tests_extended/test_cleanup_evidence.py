"""Exercise real Session.send and the installed SDK with synthetic response streams."""
import base64
import contextlib
import io
import json
import unittest
import unittest.mock as mock

import requests
import urllib3

from test_legacy_wire import DIGEST, KEY, METHODS, OTHER, OWNER, Wire, legacy


SECRET = 'private-sentinel'


def exercise(change):
    tags = Wire('tags', change)
    drive = Wire('drive', lambda n, r, v, w: v)
    drive.value.update(uuid=OTHER, resource_uri=f'/api/2.0/drives/{OTHER}/')

    def adapter(self, request, **kwargs):
        wire = tags if '/tags/' in request.url else drive
        reply = wire.send(request, **kwargs)
        raw = urllib3.response.HTTPResponse(
            body=reply.raw, status=reply.status_code, headers=dict(reply.headers),
            preload_content=False, decode_content=False, request_method=request.method)
        return self.build_response(request, raw)

    env = {'CLOUDSIGMA_QA_USERNAME': SECRET, 'CLOUDSIGMA_QA_PASSWORD': SECRET,
           'CLOUDSIGMA_QA_ALLOW_MUTATIONS': 'true', 'CLOUDSIGMA_QA_SCENARIOS': 'tags,drive'}
    out, err = io.StringIO(), io.StringIO()
    run = legacy.run_scenario
    with mock.patch.object(requests.adapters.HTTPAdapter, 'send', adapter), \
            mock.patch.object(legacy, 'run_scenario',
                              side_effect=lambda *a, **kw: run(*a, **kw, sleep=lambda _: None)), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = legacy.main(env)
    basic = base64.b64encode(f'{SECRET}:{SECRET}'.encode()).decode()
    if err.getvalue() or any(s in out.getvalue() for s in (
            'private-', basic, KEY, OTHER, OWNER, 'resource_id', 'Traceback', 'https://')):
        raise AssertionError('unsafe public output')
    return code, out.getvalue().encode(), tags.methods, drive.methods


class CleanupEvidenceTests(unittest.TestCase):
    def failed(self, change, count, phase, reason, status=None, *, error='OwnershipError'):
        code, raw, tags, drive = exercise(change)
        self.assertEqual((code, tags, drive), (1, (METHODS + ['GET'] * 7)[:count], []))
        attempt, ack, final = map(json.loads, raw.splitlines())
        self.assertNotIn('cleanup_evidence', attempt)
        self.assertNotIn('cleanup_evidence', ack)
        self.assertEqual(ack['resource_sha256'], DIGEST)
        self.assertEqual(final['resource_sha256'], DIGEST)
        self.assertEqual(final['status'], 'failed')
        self.assertEqual(final['checks'], ['create', 'read_created', 'update', 'read_updated'])
        if error is None:
            self.assertEqual(final['cleanup'], {'status': 'absent'})
        else:
            self.assertEqual(final['cleanup']['status'], 'manual_review_required')
            self.assertEqual(final['cleanup']['error_type'], error)
        expected = {'phase': phase, 'reason': reason}
        if status is not None:
            expected['status_code'] = status
        if count >= 7:
            expected['delete_status'] = 204
        self.assertEqual(final['cleanup_evidence'], expected)

    def test_pre_delete_verification(self):
        def occupied(n, response, value, wire):
            return dict(value, resources=[SECRET]) if n == 5 else value

        def absent(n, response, value, wire):
            if n == 5:
                response.status_code = 404
                return {}
            return value

        self.failed(occupied, 5, 'pre_response', 'ownership_or_isolation', 200)
        self.failed(absent, 5, 'pre_response', 'already_absent', 404, error=None)

    def test_intent_is_not_an_observed_response(self):
        for at, phase in ((5, 'pre_read'), (6, 'delete_invoked'), (7, 'absence_read')):
            def lost(n, response, value, wire):
                if n == at:
                    raise requests.ConnectionError(SECRET)
                return value

            with self.subTest(phase=phase):
                self.failed(lost, at, phase, 'no_response', error='ConnectionError')

    def test_rejected_delete_response(self):
        for code, reason in ((202, 'status'), (204, 'body'), (403, 'sdk')):
            def reject(n, response, value, wire):
                if n == 6:
                    response.status_code = code
                    return b'' if code == 403 else SECRET.encode()
                return value

            with self.subTest(code=code):
                self.failed(reject, 6, 'delete_response', reason, code,
                            error='PermissionError' if code == 403 else 'OwnershipError')

    def test_response_seen_before_framing_check(self):
        def invalid(n, response, value, wire):
            if n == 6:
                response.headers['Content-Encoding'] = SECRET
            return value

        self.failed(invalid, 6, 'delete_response', 'framing', 204)

        read = urllib3.response.HTTPResponse.read

        def broken_stream(raw, *args, **kwargs):
            if raw.status == 204:
                raise OSError(SECRET)
            return read(raw, *args, **kwargs)

        with mock.patch.object(urllib3.response.HTTPResponse, 'read', broken_stream):
            self.failed(lambda n, r, v, w: v, 6, 'delete_response', 'framing', 204)

    def test_ambiguous_absence_response(self):
        for reason in ('mime', 'absence_shape', 'headers'):
            def reject(n, response, value, wire):
                if n == 7:
                    if reason == 'mime':
                        response.headers['Content-Type'] = 'text/html; ' + SECRET
                        return b''
                    if reason == 'headers':
                        response.headers['Location'] = SECRET
                    return {'error_type': SECRET}
                return value

            with self.subTest(reason=reason):
                self.failed(reject, 7, 'absence_response', reason, 404)

    def test_poll_resets_stale_response_and_preserves_budget(self):
        def pending(n, response, value, wire):
            if n >= 7:
                response.status_code = 200
                return wire.value
            return value

        def lost(n, response, value, wire):
            if n == 8:
                raise requests.ConnectionError(SECRET)
            return pending(n, response, value, wire)

        self.failed(lost, 8, 'absence_read', 'no_response', error='ConnectionError')
        self.failed(pending, 14, 'absence_response', 'not_converged', 200, error='AcceptanceError')

    def test_projection_rejects_unknown_or_non_integer_values(self):
        evidence = legacy._CleanupEvidence()
        evidence.phase, evidence.reason = 'absence_response', 'body'
        for invalid in (True, 204.0, '404', -1, 600, SECRET):
            evidence.status = evidence.delete_status = invalid
            self.assertEqual(evidence.public(), {'phase': 'absence_response', 'reason': 'body'})
        evidence.reason = SECRET
        self.assertIsNone(evidence.public())
        evidence.phase, evidence.reason = SECRET, 'sdk'
        self.assertIsNone(evidence.public())

    def test_no_diagnostics_for_success_or_prior_failure_only(self):
        code, raw, tags, drive = exercise(lambda n, r, v, w: v)
        self.assertEqual((code, tags, drive), (0, METHODS, METHODS))
        self.assertEqual(raw.count(b'\n'), 6)
        self.assertNotIn(b'cleanup_evidence', raw)

        def lost_update(n, response, value, wire):
            if n == 3:
                raise requests.ConnectionError(SECRET)
            return value

        code, raw, tags, drive = exercise(lost_update)
        self.assertEqual((code, tags, drive), (1, METHODS[:3] + METHODS[4:], []))
        self.assertEqual(json.loads(raw.splitlines()[-1])['cleanup']['status'], 'deleted')
        self.assertNotIn(b'cleanup_evidence', raw)
