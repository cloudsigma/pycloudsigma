"""No real GitHub/provider calls, user data, credentials or subprocesses."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from datetime import datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from ci import next_candidate, next_contract, next_probe, next_status

ROOT = Path(__file__).resolve().parents[1]
SECRET = 'private-SENTINEL'
PAGE = {'meta': {}, 'objects': [{'example': SECRET}]}
BODIES = {'profile': {'email': SECRET}, 'virtual_routers': PAGE, 'locations': PAGE,
          'usage': PAGE, 'capabilities': {'currencies': []}}


class Provider:
    def __init__(self):
        self.headers = {'Content-Type': 'application/json; charset=utf-8', 'X-Request-ID': SECRET}
        self.status = 200
        self.data = None
        self.requests = []
        self.closed = 0

    def request(self, method, path, headers):
        self.requests.append((method, path, headers))

    def getresponse(self):
        return self

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read(self, count):
        if self.data is not None:
            return self.data[:count]
        return json.dumps(BODIES[self.requests[-1][1].split('/')[3]]).encode()

    def close(self):
        self.closed += 1


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.provider = Provider()

    def run_probe(self, result=1, username='demo', password=SECRET):
        output = StringIO()
        env = {'CLOUDSIGMA_QA_USERNAME': username, 'CLOUDSIGMA_QA_PASSWORD': password,
               'HTTPS_PROXY': 'http://unexpected.invalid', 'CLOUDSIGMA_QA_ENDPOINT': 'http://unexpected.invalid'}
        with patch.dict(os.environ, env, clear=True), patch.object(next_probe.time, 'sleep'), \
             patch.object(next_probe.http.client, 'HTTPSConnection', return_value=self.provider) as connect, \
             redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(next_probe.main(), result)
        self.assertNotIn(SECRET, output.getvalue())
        for call in connect.call_args_list:
            self.assertEqual(call.args, ('next.cloudsigma.com',))
            self.assertEqual(call.kwargs['timeout'], 12)
            self.assertTrue(call.kwargs['context'].check_hostname)
            self.assertEqual(call.kwargs['context'].verify_mode, next_probe.ssl.CERT_REQUIRED)
        self.assertEqual(self.provider.closed, len(self.provider.requests))
        return output.getvalue()

    def test_exact_authenticated_allowlist(self):
        self.assertIn('next-read-v1', self.run_probe(0))
        paths = ['profile/', 'virtual_routers/?limit=1', 'capabilities/?limit=1',
                 'locations/?limit=1', 'usage/?limit=1']
        self.assertEqual([(m, url) for m, url, _ in self.provider.requests],
                         [('GET', '/api/2.0/' + path) for path in paths])
        for _, _, headers in self.provider.requests:
            self.assertTrue(headers['Authorization'].startswith('Basic '))
            self.assertEqual(set(headers), {'Accept', 'Authorization', 'Connection'})

    def test_credentials_required_before_any_read(self):
        for user, password in (('', SECRET), ('demo', ''), ('demo', ' '), ('a:b', SECRET)):
            self.run_probe(username=user, password=password)
        self.assertFalse(self.provider.requests)

    def test_no_redirect_or_retry_on_failure(self):
        for status in (201, 204, 302, 307, 401, 403, 404, 429, 500, 503):
            self.provider = Provider()
            self.provider.status = status
            self.provider.headers['Location'] = 'https://example.invalid/' + SECRET
            self.run_probe()
            self.assertEqual(len(self.provider.requests), 1)

    def test_bad_headers_stop(self):
        for key, value in [('Content-Type', 'text/html'), ('Retry-After', '4'),
                           ('X-RateLimit-Remaining', '0'), ('Content-Encoding', 'gzip'),
                           ('Content-Length', '4096')]:
            self.provider = Provider()
            self.provider.headers[key] = value
            self.run_probe()
            self.assertEqual(len(self.provider.requests), 1)

    def test_oversized_duplicate_invalid_or_ambiguous_json(self):
        for raw in (b'{', b'\xff', b'null', b'{"email":"a","email":"b"}',
                    b'{"email":"x","value":NaN}', b'{"email":"x"}' + b' ' * (1024 * 1024)):
            self.provider = Provider()
            self.provider.data = raw
            self.run_probe()
            self.assertEqual(len(self.provider.requests), 1)

    def test_transport_error_not_logged(self):
        with patch.object(self.provider, 'getresponse', side_effect=TimeoutError(SECRET)):
            self.run_probe()
        self.assertEqual(len(self.provider.requests), 1)

    def test_structural_constraints(self):
        for route in BODIES:
            for body in (None, [], {}, {'detail': 'failure'}, dict(BODIES[route], error='oops')):
                self.assertFalse(next_contract.valid(route, body))
        for route in ('locations', 'usage', 'virtual_routers'):
            self.assertTrue(next_contract.valid(route, {'meta': {}, 'objects': []}))
            for bad in ({'objects': []}, {'meta': [], 'objects': []},
                        {'meta': {}, 'objects': [1]}, {'meta': {}, 'objects': [PAGE, PAGE]}):
                self.assertFalse(next_contract.valid(route, bad))

    def test_installed_candidate_decodes_success_and_errors(self):
        next_candidate.replay('next-read-v1')

    def test_candidate_rejects_unknown_projection_and_wrong_path(self):
        with self.assertRaises(RuntimeError):
            next_candidate.replay('unknown')
        with patch.dict(next_candidate.ROUTES, {'usage': 'usage/?limit=2'}), self.assertRaises(AssertionError):
            next_candidate.exercise('usage', PAGE)


HEAD = 'a' * 40
BASE = 'b' * 40
STAMP = '2026-12-24T14:00:00Z'
NOW = datetime(2026, 12, 24, 14, 1, tzinfo=timezone.utc)
REPO = next_status.REPO


class GateTests(unittest.TestCase):
    def setUp(self):
        self.pr = {'number': 11, 'state': 'open', 'updated_at': STAMP, 'head': {'sha': HEAD},
                   'base': {'ref': 'master', 'sha': BASE, 'repo': {'full_name': REPO}}}
        self.event = {'repository': {'full_name': REPO, 'default_branch': 'master'},
                      'action': 'opened', 'number': 11, 'pull_request': self.pr}
        self.env = {'GITHUB_REPOSITORY': REPO, 'GITHUB_EVENT_NAME': 'pull_request_target',
                    'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '1',
                    'GITHUB_REF': 'refs/heads/master', 'GITHUB_SHA': BASE}
        self.gate = next_status.Gate(self.event, self.env)
        self.run = {'id': 42, 'run_attempt': 1, 'run_number': 17, 'status': 'in_progress',
                    'path': '.github/workflows/next-live.yml', 'event': 'pull_request_target',
                    'display_title': f'NEXT PR 11 {HEAD} {STAMP}'}
        self.runs = [self.run]
        self.rows = []
        mock = patch.object(next_status, 'github', side_effect=self.api)
        mock.start()
        self.addCleanup(mock.stop)

    def api(self, path, payload=None):
        if payload is not None:
            self.assertEqual(path, '/statuses/' + HEAD)
            self.assertEqual(set(payload), {'state', 'context', 'description', 'target_url'})
            row = dict(payload, creator={'id': 41898282}, id=len(self.rows) + 1, created_at=STAMP)
            self.rows.insert(0, row)
            return row
        if path == '/pulls/11':
            return self.pr
        if path == '/commits/' + HEAD + '/statuses?per_page=100':
            return self.rows
        self.assertEqual(path, '/actions/workflows/next-live.yml/runs?event=pull_request_target&per_page=100&exclude_pull_requests=true')
        return {'workflow_runs': self.runs}

    def success(self):
        self.gate.publish('pending')
        self.gate.publish('success')
        self.run.update(status='completed', conclusion='success')

    def test_open_reopen_sync_and_real_retarget_only(self):
        for action in ('opened', 'reopened', 'synchronize', 'edited'):
            event = dict(self.event, action=action, changes={'base': {'ref': {'from': 'other'}}})
            self.assertEqual(next_status.Gate(event, self.env).head, HEAD)
        for action in ('edited', 'closed', 'labeled', 'ready_for_review'):
            with self.assertRaises(ValueError):
                next_status.Gate(dict(self.event, action=action, changes={'title': {}}), self.env)

    def test_invalid_context_and_untrusted_inputs_rejected(self):
        for key, value in [('GITHUB_SHA', HEAD), ('GITHUB_REPOSITORY', 'other/repo'),
                           ('GITHUB_REF', 'refs/heads/other'), ('GITHUB_EVENT_NAME', 'pull_request')]:
            with self.assertRaises(ValueError):
                next_status.Gate(self.event, dict(self.env, **{key: value}))
        for number in (True, '11', -1, '11; echo'):
            with self.assertRaises(ValueError):
                next_status.Gate(dict(self.event, number=number), self.env)
        for head in ('', 'a' * 39, HEAD + '/statuses', HEAD.upper()):
            self.pr['head']['sha'] = head
            with self.assertRaises(ValueError):
                next_status.Gate(self.event, self.env)

    def test_publishes_only_on_valid_head_and_attempt(self):
        self.success()
        self.assertEqual([s['state'] for s in self.rows], ['success', 'pending'])
        self.assertEqual(self.rows[0]['context'], 'next/live-read')
        self.assertEqual(self.rows[0]['description'], 'next-read-v1')
        self.assertTrue(self.gate.ready(NOW))

    def test_no_final_without_own_pending(self):
        with self.assertRaises(ValueError):
            self.gate.publish('success')
        self.gate.publish('pending')
        self.rows[0]['target_url'] += '/other'
        with self.assertRaises(ValueError):
            self.gate.publish('success')
        self.assertEqual(len(self.rows), 1)

    def test_head_base_or_state_change_prevents_final(self):
        self.gate.publish('pending')
        initial = deepcopy(self.pr)
        for field, value in [('state', 'closed'), ('base', dict(initial['base'], ref='other')),
                             ('base', dict(initial['base'], sha=HEAD)), ('head', {'sha': BASE})]:
            self.pr = dict(initial, **{field: value})
            with self.assertRaises(ValueError):
                self.gate.publish('success')
        self.assertEqual(len(self.rows), 1)

    def test_newer_queued_run_or_new_attempt_prevents_success(self):
        self.gate.publish('pending')
        self.runs.append(dict(self.run, id=43, run_number=18, status='queued'))
        with self.assertRaises(ValueError):
            self.gate.publish('success')
        self.runs.pop()
        self.run['run_attempt'] = 2
        with self.assertRaises(ValueError):
            self.gate.publish('success')
        self.assertEqual(len(self.rows), 1)

    def test_probe_failure_never_qualifies(self):
        self.gate.publish('pending')
        self.gate.publish('failure')
        self.run.update(status='completed', conclusion='failure')
        with self.assertRaises(ValueError):
            self.gate.ready(NOW)
        self.assertEqual(self.rows[0]['state'], 'failure')

    def test_replay_rejects_stale_or_forged_evidence(self):
        self.success()
        row = self.rows[0]
        for key, value in [('state', 'pending'), ('creator', {'id': 1}), ('target_url', 'https://example.invalid'),
                           ('description', 'wrong'), ('created_at', '2026-12-23T14:00:00Z')]:
            self.rows[0] = dict(row, **{key: value})
            with self.assertRaises(ValueError):
                self.gate.ready(NOW)
        self.rows.clear()
        with self.assertRaises(ValueError):
            self.gate.ready(NOW)

    def test_older_same_sha_event_does_not_pair(self):
        self.success()
        self.run['display_title'] += 'other'
        self.assertFalse(self.gate.ready(NOW))
        self.runs.clear()
        with patch.object(next_status.time, 'sleep'), self.assertRaises(TimeoutError):
            self.gate.wait()

    def test_candidate_rechecks_run_after_reading_status(self):
        self.success()
        with patch.object(self.gate, 'latest', side_effect=[self.run, dict(self.run, run_attempt=2)]), \
             self.assertRaises(ValueError):
            self.gate.ready(NOW)

    def test_github_errors_fail_closed_without_logging_details(self):
        output = StringIO()
        with patch.dict(os.environ, dict(self.env, GITHUB_EVENT_PATH='event'), clear=True), \
             patch.object(Path, 'read_bytes', return_value=json.dumps(self.event).encode()), \
             patch.object(next_status, 'github', side_effect=OSError(SECRET)), redirect_stdout(output):
            self.assertEqual(next_status.main('pending'), 1)
        self.assertNotIn(SECRET, output.getvalue())
        self.assertFalse(self.rows)


class IsolationTests(unittest.TestCase):
    def test_target_only_trusted_immutable_checkouts(self):
        trusted = (ROOT / '.github/workflows/next-live.yml').read_text()
        self.assertEqual(trusted.count('ref: ${{ github.sha }}'), 3)
        self.assertEqual(trusted.count('persist-credentials: false'), 3)
        self.assertEqual(trusted.count('statuses: write'), 2)
        begin, rest = trusted.split('\n  probe:\n')
        probe, finish = rest.split('\n  finish:\n')
        self.assertNotIn('secrets.', begin + finish)
        self.assertNotIn(': write', probe)
        for forbidden in ('pip ', 'actions/cache', 'artifact', 'setup-python', 'pull_request.head.ref'):
            self.assertNotIn(forbidden, trusted)

    def test_candidate_readonly_and_not_implicitly_merge_ref(self):
        candidate = (ROOT / '.github/workflows/next-candidate.yml').read_text()
        for forbidden in ('secrets.', 'CLOUDSIGMA_QA_', ': write', 'pull_request_target:'):
            self.assertNotIn(forbidden, candidate)
        self.assertIn('ref: ${{ github.event.pull_request.head.sha }}', candidate)
        self.assertIn('persist-credentials: false', candidate)
        self.assertIn('ci/next_status.py wait', candidate)
        self.assertIn('NEXT bootstrap (synthetic only)', candidate)

    def test_serialized_with_existing_lifecycle(self):
        for workflow in ('live-qa.yml', 'next-live.yml'):
            text = (ROOT / '.github/workflows' / workflow).read_text()
            self.assertIn('group: next-qa-account\n  cancel-in-progress: false\n  queue: max', text)
            self.assertIn("github.ref == 'refs/heads/master'", text)
