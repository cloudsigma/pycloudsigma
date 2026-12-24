"""Synthetic REST metadata only. No credentials, PR checkout, logs or live APIs."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from io import StringIO
import json
import os
import unittest
from unittest.mock import patch

from ci import next_freshness as gate
from ci import next_status


BASE, HEAD, MERGE = 'b' * 40, 'c' * 40, 'd' * 40
START = datetime(2026, 12, 1, tzinfo=timezone.utc)
ARGS = ['7', HEAD, BASE, 'rjcloudsigma']
READ = gate.get
REPO = dict(id=gate.REPO_ID, full_name=gate.REPO, default_branch='master')
ACTOR = dict(id=8023624, login='rjcloudsigma', type='User')
SUCCESS = dict(status='completed', conclusion='success')


def stamp(offset):
    return (START + timedelta(seconds=offset)).strftime('%Y-%m-%dT%H:%M:%SZ')


def job(run, name, identifier, start, end, names):
    steps = [dict(SUCCESS, name=n, started_at=stamp(start), completed_at=stamp(start))
             for n in ('Set up job', *names, 'Complete job')]
    steps[-2]['completed_at'] = steps[-1]['started_at'] = steps[-1]['completed_at'] = stamp(end)
    return dict(SUCCESS, id=identifier, name=name, run_id=run['id'], run_attempt=run['run_attempt'],
                head_sha=run['head_sha'], head_branch=run['head_branch'], check_run_url='check',
                started_at=stamp(start), completed_at=stamp(end), steps=steps)


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.clock = START + timedelta(seconds=100)
        self.pr = dict(id=17, number=7, state='open', user=ACTOR, draft=False, mergeable=True,
                       mergeable_state='clean', merge_commit_sha=MERGE,
                       head=dict(repo=REPO, sha=HEAD, ref='feature'), base=dict(repo=REPO, sha=BASE, ref='master'))
        self.candidate = dict(SUCCESS, id=22, run_attempt=2, run_number=9, actor=ACTOR, triggering_actor=ACTOR,
                              path='.github/workflows/next-candidate.yml', event='pull_request', head_sha=HEAD,
                              workflow_id=gate.CANDIDATE_ID, head_branch='feature', repository=REPO,
                              head_repository=REPO, display_title=f'N1 7 {BASE} {HEAD}', pull_requests=[deepcopy(self.pr)],
                              run_started_at=stamp(0), updated_at=stamp(22))
        self.live = dict(self.candidate, id=35, run_attempt=3, run_number=12, workflow_id=gate.LIVE_ID,
                         path='.github/workflows/next-live.yml', event='workflow_run', head_sha=BASE,
                         head_branch='master', display_title=f'NEXT live {HEAD} 22/2', pull_requests=[],
                         run_started_at=stamp(25), updated_at=stamp(76))
        self.history = {gate.CANDIDATE_ID: [self.candidate], gate.LIVE_ID: [self.live]}
        self.contract = job(self.candidate, 'NEXT candidate contract', 301, 2, 20,
                            (*gate.STEPS, 'Post Set up candidate Python', 'Post Checkout exact candidate'))
        self.jobs = [job(self.live, 'begin', 302, 27, 34,
                         ('Load trusted master helpers', 'Publish pending on verified PR head')),
                     job(self.live, 'probe', 303, 36, 55,
                         ('Load trusted master helpers', 'Validate successful candidate attempt',
                          'Fixed authenticated NEXT reads')),
                     job(self.live, 'finish', 304, 57, 75,
                         ('Load trusted master helpers', 'Finalize verified PR status'))]
        tree = dict(truncated=False, tree=[dict(path=p, type='blob', sha='a' * 40, mode='100644') for p in (
            '.github/workflows/next-candidate.yml', 'ci/next_candidate.py', 'ci/next_contract.py')])
        bot = dict(login='github-actions[bot]', type='Bot', id=41898282)
        green = dict(id=402, context='next/live-read', state='success', created_at=stamp(65), creator=bot,
                     description='next-read-v1 PR 7 candidate 22/2 live 35/3',
                     target_url='https://github.com/cloudsigma/pycloudsigma/actions/runs/35/attempts/3')
        self.rows = [green, dict(green, state='pending', id=401, created_at=stamp(30))]
        self.check = dict(SUCCESS, id=301, url='check', head_sha=HEAD, name='NEXT candidate contract',
                          app=dict(id=15368, slug='github-actions'))
        self.responses = {
            '': REPO, '/pulls/7': self.pr, '/git/ref/heads/master': {'object': {'sha': BASE}},
            f'/git/commits/{MERGE}': dict(sha=MERGE, parents=[dict(sha=BASE), dict(sha=HEAD)], tree=dict(sha='e' * 40)),
            f'/commits?sha={HEAD}&per_page=1': [dict(sha=HEAD, author=ACTOR, committer=ACTOR,
                                                   commit=dict(tree=dict(sha='e' * 40)))],
            f'/commits/{HEAD}/pulls?per_page=100': [deepcopy(self.pr)],
            f'/git/trees/{HEAD}?recursive=1': tree, f'/git/trees/{BASE}?recursive=1': deepcopy(tree),
            '/actions/runs/22': self.candidate, '/actions/runs/35': self.live,
            '/actions/runs/22/attempts/2/jobs?per_page=100': dict(total_count=1, jobs=[self.contract]),
            '/actions/runs/35/attempts/3/jobs?per_page=100': dict(total_count=3, jobs=self.jobs),
            f'/commits/{HEAD}/check-runs?filter=latest&per_page=100': dict(total_count=1, check_runs=[self.check]),
            f'/commits/{MERGE}/check-runs?per_page=100': dict(total_count=0, check_runs=[]),
            f'/commits/{MERGE}/statuses?per_page=100': [],
            f'/commits/{HEAD}/statuses?per_page=100': self.rows,
            f'/commits/{HEAD}/status?per_page=100': dict(sha=HEAD, state='success', total_count=1,
                                                         statuses=[deepcopy(green)]),
        }
        for run, name in ((self.candidate, 'NEXT wheel qualification'), (self.live, 'Trusted NEXT read')):
            self.responses['/actions/workflows/' + run['path'].split('/')[-1]] = dict(
                id=run['workflow_id'], state='active', name=name, path=run['path'])
        self.calls = []
        for p in (patch.object(gate, 'get', side_effect=self.api), patch.object(gate, 'now', side_effect=lambda: self.clock),
                  patch.object(next_status, 'github', side_effect=AssertionError('writer transport forbidden'))):
            p.start()
            self.addCleanup(p.stop)

    def api(self, path):
        self.calls.append(path)
        for wid, runs in self.history.items():
            if path.startswith(f'/actions/workflows/{wid}/runs?'):
                return dict(total_count=len(runs), workflow_runs=deepcopy(runs))
        return deepcopy(self.responses[path])

    def run_cli(self, expected=1, args=ARGS):
        out, err = StringIO(), StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            self.assertEqual(gate.main(args), expected)
        self.assertNotIn('untrusted-text', out.getvalue() + err.getvalue())
        self.assertEqual(bool(out.getvalue()), not expected)
        next_status.github.assert_not_called()

    def reject(self, row, **changes):
        for key, value in changes.items():
            with self.subTest(field=key), patch.dict(row, {key: value}):
                self.run_cli()

    def test_bound_successful_retries_two_sweeps(self):
        self.run_cli(0)
        self.assertEqual(self.calls.count('/actions/runs/22/attempts/2/jobs?per_page=100'), 2)
        self.assertEqual(self.calls.count('/actions/runs/35/attempts/3/jobs?per_page=100'), 2)
        self.assertFalse(any('/contents/' in path or '/logs' in path for path in self.calls))

    def test_anonymous_full_sweeps_and_second_pass_failure(self):
        # Exercise the real transport, with only the HTTPS boundary replaced.
        with patch.dict(os.environ, {}, clear=True), patch.object(gate.http.client, 'HTTPSConnection') as connect:
            connection = connect.return_value
            reply = connection.getresponse.return_value
            reply.status = 200
            reply.getheader.side_effect = {'Date': format_datetime(self.clock)}.get

            def read(limit):
                method, url = connection.request.call_args.args
                self.assertEqual(method, 'GET')
                self.assertNotIn('Authorization', connection.request.call_args.kwargs['headers'])
                self.assertEqual(limit, 4_000_001)
                return json.dumps(self.api(url.removeprefix('/repos/' + gate.REPO))).encode()

            reply.read.side_effect = read
            gate.get.side_effect = READ
            self.run_cli(0)
            self.assertEqual(self.calls.count(''), 2)
            self.assertEqual(self.calls.count('/actions/runs/35/attempts/3/jobs?per_page=100'), 2)
            half = len(self.calls) // 2
            connection.reset_mock()
            reply.status = 200
            connection.getresponse.side_effect = [reply] * half + [type('RateLimit', (), {'status': 429})()]
            self.run_cli()
            self.assertEqual(connection.request.call_count, half + 1)

    def test_consistent_wrong_coordinator_id_or_login_is_rejected(self):
        for changes in ({'id': 8023625}, {'login': 'rjcloudsigma-other'}):
            with self.subTest(changes=changes), patch.dict(ACTOR, changes):
                self.run_cli()

    def test_expiry_skew_margin_and_future(self):
        for age, result in ((1769, 0), (1770, 1), (1800, 1), (1801, 1), (75, 1), (-31, 1)):
            self.clock = START + timedelta(seconds=age)
            self.run_cli(result)

    def test_expires_during_verification(self):
        with patch.object(gate, 'now', side_effect=[self.clock, self.clock, START + timedelta(minutes=30)]):
            self.run_cli()

    def test_wrong_or_ambiguous_pull_and_base(self):
        self.reject(self.pr, number=8, state='closed', draft=True, mergeable=None, mergeable_state='behind')
        self.reject(self.pr['head'], ref='different', sha=BASE, repo=dict(REPO, id=3))
        self.reject(self.pr['base'], ref='trunk', sha=HEAD)
        self.reject(self.responses['/git/ref/heads/master']['object'], sha=HEAD)
        self.reject(self.responses[f'/git/commits/{MERGE}'], parents=[], tree=dict(sha='a' * 40))
        self.reject(self.candidate, pull_requests=[], display_title='untrusted-text')
        self.responses[f'/commits/{HEAD}/pulls?per_page=100'].append(self.pr)
        self.run_cli()

    def test_workflow_and_recipe_identity(self):
        self.reject(self.responses['/actions/workflows/next-live.yml'], id=1, state='disabled')
        self.reject(self.responses[f'/git/trees/{HEAD}?recursive=1'], truncated=True)
        self.reject(self.responses[f'/git/trees/{HEAD}?recursive=1']['tree'][0], mode='120000', sha='f' * 40)
        self.reject(self.live, head_sha=HEAD, head_branch='feature', display_title=f'NEXT live {HEAD} 22/1')

    def test_actor_and_triggering_actor_must_match_reviewed_operator(self):
        self.run_cli(args=[*ARGS[:3], 'different'])
        self.reject(self.responses[f'/commits?sha={HEAD}&per_page=1'][0],
                    author=dict(ACTOR, id=300), committer=None, sha=BASE)
        for run in (self.candidate, self.live):
            self.reject(run, actor=dict(ACTOR, id=72), triggering_actor=dict(ACTOR, type='Bot'))

    def test_higher_or_cancelled_latest_never_falls_back_to_green(self):
        for run in (self.candidate, self.live):
            self.reject(run, conclusion='cancelled', status='queued', run_attempt=8)
            later = dict(run, id=50, run_number=60, run_started_at=stamp(80), conclusion='cancelled')
            self.responses['/actions/runs/50'] = later
            with patch.dict(self.history, {run['workflow_id']: [run, later]}):
                self.run_cli()

    def test_lower_number_retry_overlap_tie_or_detail_drift(self):
        for run in (self.candidate, self.live):
            old = dict(run, id=4, run_number=2, run_attempt=4, run_started_at=stamp(-50), updated_at=stamp(-40),
                       conclusion='cancelled')
            self.responses['/actions/runs/4'] = old
            with patch.dict(self.history, {run['workflow_id']: [old, run]}):
                self.run_cli(0)
                self.reject(old, status='queued', updated_at=run['run_started_at'], run_number=run['run_number'])
                with patch.dict(old, updated_at=stamp(50)):
                    self.run_cli()
                with patch.dict(self.responses, {'/actions/runs/4': dict(old, run_attempt=5)}):
                    self.run_cli()

    def test_capped_history_and_short_listing_block(self):
        for wid in self.history:
            def short_page(path):
                data = self.api(path)
                if path.startswith(f'/actions/workflows/{wid}/runs?'):
                    data['total_count'] = 1000 if wid == gate.LIVE_ID else 2
                return data
            gate.get.side_effect = short_page
            self.run_cli()
        gate.get.side_effect = self.api
        self.rows.extend([dict(self.rows[0], context='different')] * 98)
        self.run_cli()

    def test_current_detail_conflict_and_incomplete_history(self):
        for run in (self.candidate, self.live):
            with patch.dict(self.responses, {'/actions/runs/%d' % run['id']: dict(run, updated_at=stamp(99))}):
                self.run_cli()
            with patch.dict(self.history, {run['workflow_id']: []}):
                self.run_cli()

    def test_missing_skipped_reordered_steps_and_partial_attempts(self):
        for row in [self.contract, *self.jobs]:
            self.reject(row, run_attempt=1, run_id=10, name='imposter', conclusion='neutral',
                        steps=row['steps'][:-1], completed_at=stamp(999), started_at=stamp(-1))
            self.reject(row['steps'][1], conclusion='skipped', status='queued', started_at=stamp(-1),
                        completed_at=stamp(999), name='untrusted-text')
            with patch.dict(row, steps=list(reversed(row['steps']))):
                self.run_cli()
        self.jobs.pop()
        self.run_cli()

    def test_status_origin_attempt_order_and_timestamp(self):
        for row in self.rows:
            self.reject(row, context='NEXT/live-read', state='failure', description='untrusted-text',
                        target_url='wrong', created_at=stamp(-3600), creator=dict(row['creator'], id=1))
            self.reject(row['creator'], login='imposter', type='User')
        self.reject(self.responses[f'/commits/{HEAD}/status?per_page=100']['statuses'][0], id=1)
        self.rows.insert(0, dict(self.rows[0], id=500, state='pending', context='NEXT/LIVE-READ'))
        self.run_cli()

    def test_conflicting_receipt_or_missing_pending(self):
        self.rows.append(dict(self.rows[0], id=501, created_at=stamp(-20)))
        self.run_cli()
        self.rows.pop()
        self.rows.pop()
        self.run_cli()

    def test_check_app_job_conflicts_and_merge_rollup(self):
        self.reject(self.check, id=99, name='next/live-read', conclusion='skipped', url='different')
        self.reject(self.check['app'], id=1, slug='unexpected')
        self.responses[f'/commits/{MERGE}/statuses?per_page=100'].append(self.rows[0])
        self.run_cli()

    def test_second_read_conflict_and_redacted_errors(self):
        def change(path):
            if path == '' and self.calls:
                self.rows[0]['id'] = 599
                self.responses[f'/commits/{HEAD}/status?per_page=100']['statuses'][0]['id'] = 599
            return self.api(path)
        gate.get.side_effect = change
        self.run_cli()
        gate.get.side_effect = OSError('untrusted-text')
        self.run_cli()

    def test_no_write_mode_or_untrusted_arguments(self):
        for args in (['finish'], ['pending'], [*ARGS, 'success'], ['7', 'x', BASE, 'rjcloudsigma'],
                     ['../', HEAD, BASE, 'rjcloudsigma'], ['7', HEAD, BASE, 'untrusted-text/']):
            self.run_cli(args=args)
        self.assertFalse(self.calls)


class ReadTransportTests(unittest.TestCase):
    def test_fixed_get_only_and_clock_drift(self):
        with patch.dict(os.environ, GH_TOKEN='synthetic'), patch.object(gate, 'now', return_value=START), \
                patch.object(gate.http.client, 'HTTPSConnection') as connect:
            connection = connect.return_value
            reply = connection.getresponse.return_value
            reply.status = 200
            reply.read.return_value = b'{}'
            for drift in (-30, 30, -31, 31):
                reply.getheader.side_effect = {'Date': format_datetime(START + timedelta(seconds=drift))}.get
                if abs(drift) <= 30:
                    self.assertEqual(gate.get('/pulls/7'), {})
                else:
                    with self.assertRaises(ValueError):
                        gate.get('/pulls/7')
            reply.status = 302
            with self.assertRaises(ValueError):
                gate.get('/pulls/7')
            self.assertTrue(all(call.args == ('api.github.com',) for call in connect.call_args_list))
            self.assertTrue(all(call.args == ('GET', '/repos/cloudsigma/pycloudsigma/pulls/7')
                                for call in connection.request.call_args_list))
            self.assertTrue(all(call.kwargs['headers']['Authorization'] == 'Bearer synthetic'
                                for call in connection.request.call_args_list))
            self.assertEqual(connection.close.call_count, 5)

    def test_anonymous_fail_closed_and_no_sensitive_output(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(gate, 'now', return_value=START), \
                patch.object(gate.http.client, 'HTTPSConnection') as connect:
            connection = connect.return_value
            reply = connection.getresponse.return_value
            for status, headers, body in (
                    (302, {}, b''), (401, {}, b''), (403, {}, b''), (429, {}, b''), (500, {}, b''),
                    (200, {'Retry-After': '10'}, b'{}'), (200, {'X-RateLimit-Remaining': '0'}, b'{}'),
                    (200, {'Date': 'untrusted-text'}, b'{}'), (200, {}, b'untrusted-text'),
                    (200, {}, b'x' * 4_000_001)):
                with self.subTest(status=status, headers=headers):
                    connection.reset_mock()
                    reply.status = status
                    reply.getheader.side_effect = {'Date': format_datetime(START), **headers}.get
                    reply.read.return_value = body
                    out, err = StringIO(), StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        self.assertEqual(gate.main(ARGS), 1)
                    self.assertEqual(out.getvalue(), '')
                    self.assertEqual(err.getvalue(), 'NEXT blocked: missing, changed, conflicting or stale evidence\n')
                    self.assertEqual(connection.request.call_count, 1)
                    self.assertNotIn('Authorization', connection.request.call_args.kwargs['headers'])
                    connection.close.assert_called_once_with()
                    if status != 200 or headers:
                        reply.read.assert_not_called()
