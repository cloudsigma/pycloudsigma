"""No real GitHub/provider calls, user data, credentials or subprocesses."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from datetime import datetime, timezone, timedelta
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
STAMP = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
STALE = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
REPO = next_status.REPO
REPOSITORY = {'id': 10505964, 'full_name': REPO, 'default_branch': 'master'}
USER = {'id': 1234, 'login': 'pat', 'type': 'User'}
BOT = {'id': 41898282, 'login': 'github-actions[bot]', 'type': 'Bot'}


class GateTests(unittest.TestCase):
    def setUp(self):
        self.pr = {'number': 11, 'id': 111, 'state': 'open',
                   'head': {'sha': HEAD, 'ref': 'feature', 'repo': dict(REPOSITORY)},
                   'base': {'ref': 'master', 'sha': BASE, 'repo': dict(REPOSITORY)}}
        self.associations = [deepcopy(self.pr)]
        self.source = {'id': 20, 'run_attempt': 1, 'run_number': 10, 'status': 'completed',
                       'path': '.github/workflows/next-candidate.yml', 'event': 'pull_request',
                       'actor': USER, 'triggering_actor': USER, 'workflow_id': 466967392,
                       'run_started_at': STAMP, 'updated_at': STAMP, 'conclusion': 'success',
                       'head_sha': HEAD, 'head_branch': 'feature', 'pull_requests': [deepcopy(self.pr)],
                       'head_repository': dict(REPOSITORY), 'repository': REPOSITORY,
                       'display_title': f'N1 11 {BASE} {HEAD}'}
        self.workflow = {'id': 466967392, 'path': self.source['path'], 'name': 'NEXT wheel qualification',
                         'state': 'active'}
        self.event = {'repository': REPOSITORY, 'action': 'completed', 'workflow': deepcopy(self.workflow),
                      'workflow_run': deepcopy(self.source)}
        self.env = {'GITHUB_REPOSITORY': REPO, 'GITHUB_EVENT_NAME': 'workflow_run',
                    'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_WORKFLOW_SHA': BASE,
                    'GITHUB_ACTOR_ID': '1234', 'GITHUB_ACTOR': 'pat', 'GITHUB_TRIGGERING_ACTOR': 'pat',
                    'GITHUB_REF': 'refs/heads/master', 'GITHUB_SHA': BASE}
        self.live = dict(self.source, id=42, path='.github/workflows/next-live.yml', workflow_id=700,
                         event='workflow_run', head_sha=BASE, head_branch='master', status='in_progress',
                         display_title=f'NEXT live {HEAD} 20/1', conclusion=None)
        self.lives = [self.live]
        self.live_detail = deepcopy(self.live)
        self.previous_detail = self.predecessor()
        self.runs = [self.source]
        self.job = {'name': 'NEXT candidate contract', 'run_id': 20, 'run_attempt': 1, 'head_sha': HEAD,
                    'head_branch': 'feature', 'completed_at': STAMP, 'status': 'completed', 'conclusion': 'success',
                    'steps': [dict(name=name, status='completed', conclusion='success') for name in next_status.STEPS]}
        self.jobs = [self.job]
        self.rows = []
        self.tree = {'truncated': False, 'tree': [dict(path=path, type='blob', mode='100644', sha='f' * 40)
                     for path in ('.github/workflows/next-candidate.yml', 'ci/next_candidate.py', 'ci/next_contract.py')]}
        self.baseline = deepcopy(self.tree)
        self.master = BASE
        self.gate = next_status.Gate(self.event, self.env)
        mock = patch.object(next_status, 'github', side_effect=self.api)
        mock.start()
        self.addCleanup(mock.stop)

    def api(self, path, payload=None):
        if payload is not None:
            self.assertEqual(path, '/statuses/' + HEAD)
            self.assertEqual(set(payload), {'state', 'context', 'description', 'target_url'})
            row = dict(payload, creator=BOT, id=len(self.rows) + 1, created_at=STAMP)
            self.rows.insert(0, row)
            return row
        if path.startswith('/actions/workflows/700/runs?'):
            self.assertRegex(path, r'^/actions/workflows/700/runs\?event=workflow_run&per_page=100'
                                   r'&exclude_pull_requests=true&created=%3E%3D\d{4}-\d{2}-\d{2}&page=\d+$')
            offset = (int(path.rsplit('=', 1)[1]) - 1) * 100
            return {'total_count': len(self.lives), 'workflow_runs': self.lives[offset:offset + 100]}
        return {
            '/actions/runs/42': self.live_detail,
            '/actions/runs/41': self.previous_detail,
            '/actions/workflows/next-candidate.yml': self.workflow,
            '/actions/workflows/next-live.yml': dict(self.workflow, id=700, path=self.live['path'],
                                                     name='Trusted NEXT read'),
            '/actions/runs/20': self.source,
            '/actions/runs/20/attempts/1/jobs?per_page=100': {'total_count': len(self.jobs), 'jobs': self.jobs},
            f'/actions/workflows/466967392/runs?event=pull_request&head_sha={HEAD}&per_page=100':
                {'total_count': len(self.runs), 'workflow_runs': self.runs},
            '/pulls/11': self.pr,
            f'/git/trees/{HEAD}?recursive=1': self.tree,
            f'/git/trees/{BASE}?recursive=1': self.baseline,
            '/git/ref/heads/master': {'object': {'sha': self.master}},
            f'/commits/{HEAD}/pulls?per_page=100': self.associations,
            f'/commits/{HEAD}/statuses?per_page=100': self.rows,
        }[path]

    def success(self):
        self.gate.publish('pending')
        self.gate.current()
        self.gate.publish('success')

    def test_completed_default_context_only(self):
        for key, value in [('GITHUB_SHA', HEAD), ('GITHUB_WORKFLOW_SHA', HEAD), ('GITHUB_REPOSITORY', 'other/repo'),
                           ('GITHUB_REF', 'refs/heads/other'), ('GITHUB_EVENT_NAME', 'pull_request')]:
            with self.assertRaises(ValueError):
                next_status.Gate(self.event, dict(self.env, **{key: value}))
        for key, value in [('action', 'requested'), ('workflow', dict(self.workflow, id=1)),
                           ('repository', dict(REPOSITORY, id=1)), ('repository', dict(REPOSITORY, default_branch='dev'))]:
            with self.assertRaises(ValueError):
                next_status.Gate(dict(self.event, **{key: value}), self.env)

    def test_invalid_context_and_untrusted_inputs_rejected(self):
        for key, value in [('event', 'push'), ('id', True), ('run_attempt', -1), ('workflow_id', 7),
                           ('head_sha', HEAD + '/statuses'), ('head_sha', HEAD.upper()), ('head_sha', ''),
                           ('status', 'queued'), ('repository', dict(REPOSITORY, full_name='other/repo')),
                           ('display_title', 'N1 11;echo'), ('path', 'wrong'), ('actor', dict(USER, id=False))]:
            with self.assertRaises(ValueError):
                next_status.Gate(dict(self.event, workflow_run=dict(self.source, **{key: value})), self.env)

    def test_publishes_only_on_valid_head_and_attempt(self):
        self.success()
        self.assertEqual([s['state'] for s in self.rows], ['success', 'pending'])
        self.assertEqual(self.rows[0]['context'], 'next/live-read')
        self.assertEqual(self.rows[0]['description'], 'next-read-v1 PR 11 candidate 20/1 live 42/1')
        self.assertTrue(self.rows[0]['target_url'].endswith('/actions/runs/42/attempts/1'))

    def test_no_final_without_own_pending(self):
        with self.assertRaises(ValueError):
            self.gate.publish('success')
        self.gate.publish('pending')
        row = self.rows[0]
        for key, value in [('target_url', 'https://example.invalid'), ('creator', dict(BOT, id=9)),
                           ('creator', dict(BOT, login='other')), ('context', 'NEXT/live-read'),
                           ('description', 'wrong'), ('created_at', STALE), ('state', 'success')]:
            self.rows[0] = dict(row, **{key: value})
            with self.assertRaises(ValueError):
                self.gate.publish('success')
        self.assertEqual(len(self.rows), 1)

    def test_head_base_or_state_change_prevents_final(self):
        self.gate.publish('pending')
        initial = deepcopy(self.pr)
        for field, value in [('state', 'closed'), ('number', 12), ('base', dict(initial['base'], ref='other')),
                             ('base', dict(initial['base'], sha=HEAD)), ('head', dict(initial['head'], sha=BASE)),
                             ('head', dict(initial['head'], repo={'id': 3})), ('head', dict(initial['head'], ref='x'))]:
            self.pr = dict(initial, **{field: value})
            with self.assertRaises(ValueError):
                self.gate.publish('success')
        self.pr = initial
        self.master = HEAD
        with self.assertRaises(ValueError):
            self.gate.publish('success')
        self.assertEqual(len(self.rows), 1)

    def test_newer_queued_run_or_new_attempt_prevents_success(self):
        self.gate.publish('pending')
        for runs in [self.runs, self.lives]:
            runs.append(dict(runs[0], id=43, run_number=18, status='queued'))
            with self.assertRaises(ValueError):
                self.gate.publish('success')
            runs.pop()
            runs[0]['run_attempt'] = 2
            with self.assertRaises(ValueError):
                self.gate.publish('success')
            runs[0]['run_attempt'] = 1
        self.runs.append(dict(self.source, id=19, run_number=9, run_attempt=2))
        with self.assertRaises(ValueError):
            self.gate.publish('success')
        self.assertEqual(len(self.rows), 1)

    def predecessor(self, **changes):
        run = dict(self.live, id=41, run_number=9, run_attempt=2, run_started_at=STALE,
                   updated_at=STALE, status='completed', conclusion='cancelled',
                   display_title=f'NEXT live {HEAD} 19/1')
        return dict(run, **changes)

    def test_lower_number_live_rerun_must_finish_strictly_before_current_attempt(self):
        self.gate.publish('pending')
        later = (datetime.now(timezone.utc) + timedelta(seconds=10)).strftime('%Y-%m-%dT%H:%M:%SZ')
        for changes in [dict(status='queued', conclusion=None), dict(status='in_progress', conclusion=None),
                        dict(status='waiting', conclusion=None), dict(updated_at=STAMP),
                        dict(run_started_at=STAMP, updated_at=later, conclusion='failure'),
                        dict(run_started_at=later, updated_at=later, conclusion='cancelled'),
                        dict(run_started_at=STAMP, updated_at=STALE), dict(run_attempt=False),
                        dict(run_number=10), dict(id=42), dict(conclusion=None)]:
            self.lives[:] = [self.live, self.predecessor(**changes)]
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.gate.publish('success')
        self.assertEqual([r['state'] for r in self.rows], ['pending'])
        self.lives[:] = [self.predecessor(), self.live]
        self.gate.publish('success')

    def test_stale_live_list_cannot_hide_changed_current_attempt(self):
        for change in [dict(run_attempt=2), dict(status='completed', conclusion='cancelled'),
                       dict(run_started_at=STALE), dict(triggering_actor=BOT)]:
            with patch.dict(self.live_detail, change), self.assertRaises(ValueError):
                self.gate.publish('pending')
        self.assertFalse(self.rows)

    def test_lower_run_detail_disagreement_cannot_hide_a_rerun(self):
        self.lives.append(self.predecessor())
        self.gate.publish('pending')
        for change in [dict(run_attempt=3), dict(status='queued'), dict(updated_at=STAMP),
                       dict(conclusion='failure'), dict(run_started_at=STAMP)]:
            with patch.dict(self.previous_detail, change), self.assertRaises(ValueError):
                self.gate.publish('success')
        self.assertEqual(len(self.rows), 1)

    def test_candidate_overlapping_completed_rerun_is_not_authoritative(self):
        self.runs.append(dict(self.source, id=19, run_number=9, run_attempt=2,
                              run_started_at=STALE, updated_at=STAMP, conclusion='cancelled'))
        with self.assertRaises(ValueError):
            self.gate.publish('pending')
        self.assertFalse(self.rows)

    def test_complete_live_history_paginates_and_checks_older_pages(self):
        self.lives.extend(dict(self.live, id=100 + n, run_number=100 + n,
                               display_title=f'NEXT live {BASE} {100 + n}/1') for n in range(99))
        self.lives.append(self.predecessor())
        self.gate.publish('pending')
        self.lives[-1]['updated_at'] = STAMP
        with self.assertRaises(ValueError):
            self.gate.publish('success')
        self.assertEqual(len(self.rows), 1)

    def test_partial_drifting_capped_or_duplicate_history_blocks(self):
        batch = [dict(self.live, id=100 + n, run_number=100 + n) for n in range(100)]
        for total, first, second in [(1000, batch, None), (2, [self.live], None), (101, batch, self.live),
                                     (101, batch, batch[0]), (1, [], None)]:
            pages = [dict(total_count=total, workflow_runs=first),
                     dict(total_count=102 if second is self.live else total, workflow_runs=[second])]
            with patch.object(next_status, 'github', side_effect=pages), self.assertRaises(ValueError):
                next_status.live_history(700)

    def test_ambiguous_live_titles_block(self):
        self.lives.append(self.predecessor(display_title='NEXT live ' + HEAD))
        with self.assertRaises(ValueError):
            self.gate.publish('pending')

    def test_failed_candidate_resets_old_green_but_cannot_probe(self):
        self.success()
        self.source['conclusion'] = self.event['workflow_run']['conclusion'] = 'failure'
        self.gate.publish('pending')
        with self.assertRaises(ValueError):
            self.gate.current()
        with self.assertRaises(ValueError):
            self.gate.publish('success')
        self.gate.publish('failure')
        self.assertEqual(self.rows[0]['state'], 'failure')

    def test_probe_failure_never_qualifies(self):
        self.gate.publish('pending')
        for result in ('failure', 'skipped', 'cancelled', ''):
            with patch.dict(os.environ, dict(self.env, GITHUB_EVENT_PATH='event', PROBE_RESULT=result), clear=True), \
                 patch.object(Path, 'read_bytes', return_value=json.dumps(self.event).encode()):
                self.assertEqual(next_status.main('finish'), 0)
            self.assertEqual(self.rows.pop(0)['state'], 'failure')

    def test_workflow_id_path_actor_or_api_mismatch(self):
        for obj, key, value in [(self.workflow, 'id', 701), (self.workflow, 'state', 'disabled_manually'),
                                (self.source, 'path', 'other'), (self.source, 'event', 'push'),
                                (self.source, 'triggering_actor', BOT), (self.source, 'conclusion', 'cancelled'),
                                (self.live, 'actor', BOT), (self.live, 'head_sha', HEAD),
                                (self.live, 'status', 'completed'), (self.live, 'display_title', f'NEXT live {HEAD} 20/2')]:
            with patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                self.gate.publish('pending')
        self.assertFalse(self.rows)

    def test_stale_attempt_job_or_missing_current_run(self):
        self.gate.publish('pending')
        for obj, key in [(self.source, 'updated_at'), (self.source, 'run_started_at'),
                         (self.job, 'completed_at'), (self.live, 'run_started_at')]:
            with patch.dict(obj, {key: STALE}), self.assertRaises(ValueError):
                self.gate.current()
        self.runs.clear()
        with self.assertRaises(ValueError):
            self.gate.current()
        self.lives.clear()
        with self.assertRaises(ValueError):
            self.gate.current()

    def test_fork_missing_links_requires_exact_github_association(self):
        for run in (self.source, self.event['workflow_run']):
            run.update(pull_requests=[], head_repository={'id': 345})
        for pr in (self.pr, self.associations[0]):
            pr['head']['repo'] = {'id': 345}
        self.gate = next_status.Gate(self.event, self.env)
        self.success()
        self.associations[0]['head']['repo'] = {'id': 346}
        with self.assertRaises(ValueError):
            self.gate.publish('pending')
        self.associations.clear()
        with self.assertRaises(ValueError):
            self.gate.publish('pending')

    def test_ambiguous_or_mismatched_pr_links_rejected(self):
        self.associations.append(dict(self.pr, number=12))
        with self.assertRaises(ValueError):
            self.gate.publish('pending')
        self.associations.pop()
        for links in ([], [self.pr, self.pr], [dict(self.pr, number=12)]):
            with patch.dict(self.source, pull_requests=links), self.assertRaises(ValueError):
                self.gate.publish('pending')
        self.assertFalse(self.rows)

    def test_required_job_and_steps_cannot_be_skipped_reordered_or_missing(self):
        self.gate.publish('pending')
        steps = self.job['steps']
        for key, value in [('head_sha', BASE), ('run_attempt', 2), ('run_id', 21), ('name', 'ignored'),
                           ('status', 'queued'), ('conclusion', 'neutral'), ('steps', steps[:-1]),
                           ('steps', steps[::-1]), ('steps', steps + steps)]:
            with patch.dict(self.job, {key: value}), self.assertRaises(ValueError):
                self.gate.current()
        for step in steps:
            with patch.dict(step, conclusion='skipped'), self.assertRaises(ValueError):
                self.gate.publish('success')
        self.jobs.clear()
        with self.assertRaises(ValueError):
            self.gate.current()

    def test_candidate_cannot_redefine_contract_or_driver(self):
        self.gate.publish('pending')
        for entry in self.tree['tree']:
            for field, value in [('sha', HEAD), ('mode', '120000'), ('type', 'tree')]:
                with patch.dict(entry, {field: value}), self.assertRaises(ValueError):
                    self.gate.current()
        with patch.dict(self.tree, truncated=True), self.assertRaises(ValueError):
            self.gate.current()
        self.tree['tree'].pop()
        with self.assertRaises(ValueError):
            self.gate.current()

    def test_bot_candidate_gets_no_shortcut(self):
        bot = {'type': 'Bot', 'login': 'dependabot[bot]', 'id': 49699333}
        for run in (self.source, self.event['workflow_run']):
            run.update(actor=bot, triggering_actor=bot)
        self.gate = next_status.Gate(self.event, self.env)
        self.gate.publish('pending')
        self.job['steps'][-1]['conclusion'] = 'skipped'
        with self.assertRaises(ValueError):
            self.gate.current()

    def test_recheck_final_receipt_and_attempt(self):
        self.gate.publish('pending')
        with patch.object(self.gate, 'check_live', side_effect=[None, ValueError]), self.assertRaises(ValueError):
            self.gate.publish('success')
        self.assertEqual(self.rows[0]['state'], 'failure')
        with patch.object(self.gate, 'status', return_value=dict(self.rows[1], state='pending', id=90)), self.assertRaises(ValueError):
            self.gate.publish('pending')

    def test_malformed_success_201_reconciles_verified_latest_id_then_revokes(self):
        self.gate.publish('pending')

        def malformed(path, payload=None):
            row = self.api(path, payload)
            if payload and payload['state'] == 'success':
                return {'id': row['id']}
            return row

        with patch.object(next_status, 'github', side_effect=malformed), self.assertRaises(KeyError):
            self.gate.publish('success')
        self.assertEqual([r['state'] for r in self.rows], ['failure', 'success', 'pending'])

    def test_malformed_receipt_without_reconcilable_id_or_with_conflict_never_overwrites(self):
        for changes in [dict(id=None), dict(id=True), dict(id=999), dict(creator=USER),
                        dict(description='another attempt'), dict(state='pending')]:
            self.gate.publish('pending')

            def conflict(path, payload=None):
                row = self.api(path, payload)
                return dict(row, **changes) if payload and payload['state'] == 'success' else row

            with patch.object(next_status, 'github', side_effect=conflict), self.assertRaises(ValueError):
                self.gate.publish('success')
            self.assertEqual(self.rows[0]['state'], 'success')
        self.assertFalse(any(row['state'] == 'failure' for row in self.rows))

    def test_transient_readback_error_revokes_only_after_independent_success_read(self):
        self.gate.publish('pending')
        original = self.gate.status
        reads = 0

        def transient():
            nonlocal reads
            reads += 1
            if reads == 2:
                raise OSError(SECRET)
            return original()

        with patch.object(self.gate, 'status', side_effect=transient), self.assertRaises(OSError):
            self.gate.publish('success')
        self.assertEqual([r['state'] for r in self.rows], ['failure', 'success', 'pending'])

    def test_unavailable_readback_or_lost_post_response_never_blindly_writes_failure(self):
        for lost_post in [False, True]:
            self.gate.publish('pending')

            def unavailable(path, payload=None):
                row = self.api(path, payload)
                if ((lost_post and payload and payload['state'] == 'success') or
                        (not lost_post and '/statuses?' in path and self.rows[0]['state'] == 'success')):
                    raise OSError(SECRET)
                return row

            with patch.object(next_status, 'github', side_effect=unavailable), self.assertRaises(OSError):
                self.gate.publish('success')
            self.assertEqual(self.rows[0]['state'], 'success')
        self.assertFalse(any(row['state'] == 'failure' for row in self.rows))

    def test_superseding_status_or_unverified_creator_and_attempt_prevent_revocation(self):
        for change in [dict(id=300), dict(creator=USER), dict(creator=dict(BOT, type='User')),
                       dict(description='different run'), dict(target_url='different attempt'),
                       dict(state='pending'), dict(created_at=STALE), dict(context='NEXT/live-read')]:
            self.gate.publish('pending')

            def superseded(path, payload=None):
                row = self.api(path, payload)
                if payload and payload['state'] == 'success':
                    self.rows.insert(0, dict(row, **change))
                return row

            with patch.object(next_status, 'github', side_effect=superseded), self.assertRaises(ValueError):
                self.gate.publish('success')
            self.assertFalse(any(row['state'] == 'failure' for row in self.rows))

    def test_github_errors_fail_closed_without_logging_details(self):
        output = StringIO()
        with patch.dict(os.environ, dict(self.env, GITHUB_EVENT_PATH='event'), clear=True), \
             patch.object(Path, 'read_bytes', return_value=json.dumps(self.event).encode()), \
             patch.object(next_status, 'github', side_effect=OSError(SECRET)), redirect_stdout(output):
            self.assertEqual(next_status.main('pending'), 1)
        self.assertEqual(output.getvalue().strip(), 'NEXT evidence unavailable, stale or invalid at live history')
        self.assertNotIn(SECRET, output.getvalue())
        self.assertFalse(self.rows)


class IsolationTests(unittest.TestCase):
    def test_only_trusted_default_revision_no_checkout_or_event_shell_input(self):
        trusted = (ROOT / '.github/workflows/next-live.yml').read_text()
        self.assertIn('workflow_run:\n    workflows: [NEXT wheel qualification]\n    types: [completed]', trusted)
        self.assertIn("sha != env['GITHUB_WORKFLOW_SHA']", trusted)
        self.assertIn("'next_status.py', 'next_contract.py', 'next_probe.py'", trusted)
        self.assertEqual(trusted.count('- *trusted'), 2)
        self.assertEqual(trusted.count('statuses: write'), 1)
        self.assertIn('permissions: *writer', trusted)
        begin, rest = trusted.split('\n  probe:\n')
        probe, finish = rest.split('\n  finish:\n')
        self.assertNotIn('secrets.', begin + finish)
        self.assertNotIn(': write', probe)
        self.assertNotIn('${{ github.event', trusted.split('jobs:')[1])
        self.assertNotRegex(trusted, r'(?m)^\s*(?:-\s+)?uses:')
        for forbidden in ('pip ', 'actions/cache', 'artifact', 'setup-python', 'pull_request_target',
                          'checks: write', 'id-token:', '.outputs.'):
            self.assertNotIn(forbidden, trusted)

    def test_candidate_readonly_and_not_implicitly_merge_ref(self):
        candidate = (ROOT / '.github/workflows/next-candidate.yml').read_text()
        for forbidden in ('secrets.', 'CLOUDSIGMA_QA_', ': write', 'pull_request_target:', 'if:', 'id-token:',
                          'next_status', 'bootstrap', 'github.token', 'actions: read', 'statuses: read'):
            self.assertNotIn(forbidden, candidate)
        self.assertIn('name: NEXT candidate contract\n', candidate)
        self.assertIn('types: [opened, synchronize, reopened, edited]', candidate)
        self.assertIn('ref: ${{ github.event.pull_request.head.sha }}', candidate)
        self.assertIn('persist-credentials: false', candidate)
        for step in next_status.STEPS:
            self.assertIn('name: ' + step + '\n', candidate)

    def test_serialized_with_existing_lifecycle(self):
        for workflow in ('live-qa.yml', 'next-live.yml'):
            text = (ROOT / '.github/workflows' / workflow).read_text()
            self.assertIn('group: next-qa-account\n  cancel-in-progress: false\n  queue: max', text)
            self.assertIn("github.ref == 'refs/heads/master'", text)
