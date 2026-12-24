"""GitHub-only control plane. Never reads QA credentials or imports the SDK."""
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci.next_contract import VERSION

REPO = 'cloudsigma/pycloudsigma'
CONTEXT = 'next/live-read'
REPO_ID = 10505964
CANDIDATE_ID = 466967392
CANDIDATE = 'next-candidate.yml'
LIVE = 'next-live.yml'
STEPS = ('Checkout exact candidate', 'Verify exact candidate', 'Set up candidate Python',
         'Build and install candidate wheel from sdist', 'Exercise installed SDK against synthetic ' + VERSION)
ACTIONS_BOT = 41898282


def require(condition):
    if not condition:
        raise ValueError


def github(path, payload=None):
    headers = {'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
               'Accept': 'application/vnd.github+json', 'User-Agent': 'next-read-gate',
               'Content-Type': 'application/json', 'Cache-Control': 'no-cache'}
    conn = http.client.HTTPSConnection('api.github.com', timeout=15)
    try:
        body = None if payload is None else json.dumps(payload).encode()
        conn.request('GET' if body is None else 'POST', '/repos/' + REPO + path, body, headers)
        response = conn.getresponse()
        require(response.status == (200 if body is None else 201))
        raw = response.read(4_000_001)
        require(len(raw) <= 4_000_000)
        return json.loads(raw)
    finally:
        conn.close()


def number(value):
    require(type(value) is int and value > 0)
    return value


def sha(value):
    require(re.fullmatch('[0-9a-f]{40}', value))
    return value


def timestamp(stamp):
    return datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)


def fresh(stamp):
    observed = timestamp(stamp)
    require(-30 <= (datetime.now(timezone.utc) - observed).total_seconds() <= 1800)


def repository(repo):
    require(repo['id'] == REPO_ID and repo['full_name'] == REPO)


def identity(actor):
    # Identity consistency, not authorization: no actor earns a bypass.
    login = actor['login']
    require(isinstance(login, str) and login and actor['type'] in ('User', 'Bot'))
    return number(actor['id']), login, actor['type']


def workflow(file, name, *, read=None):
    data = (read or github)('/actions/workflows/' + file)
    require(data['path'] == '.github/workflows/' + file and data['state'] == 'active' and data['name'] == name)
    return number(data['id'])


def recipe(revision, *, read=None):
    # Compare blob identities only, never download candidate files. A PR cannot
    # silently redefine next-read-v1, the driver or the job under the same name.
    paths = {'.github/workflows/' + CANDIDATE, 'ci/next_candidate.py', 'ci/next_contract.py'}
    result = (read or github)(f'/git/trees/{revision}?recursive=1')
    require(result['truncated'] is False)
    entries = {entry['path']: sha(entry['sha']) for entry in result['tree']
               if entry['path'] in paths and entry['type'] == 'blob' and entry['mode'] == '100644'}
    require(entries.keys() == paths)
    return entries


def run_identity(run):
    repository(run['repository'])
    return (number(run['id']), number(run['run_attempt']), number(run['run_number']),
            number(run['workflow_id']), run['path'], run['event'], sha(run['head_sha']),
            run['head_branch'], number(run['head_repository']['id']), run['display_title'],
            identity(run['actor']), identity(run['triggering_actor']))


def live_history(live_id, *, read=None):
    # Reruns keep the original creation date in the list. Cover GitHub's
    # 30-day rerun and 35-day execution limits, plus a day of margin. Filter
    # by creation, not head_sha (workflow_run runs on the default branch).
    since = (datetime.now(timezone.utc) - timedelta(days=66)).date().isoformat()
    path = (f'/actions/workflows/{live_id}/runs?event=workflow_run&per_page=100'
            f'&exclude_pull_requests=true&created=%3E%3D{since}')
    runs = []
    total = None
    for page in range(1, 11):
        data = (read or github)(f'{path}&page={page}')
        count = number(data['total_count'])
        if page == 1:
            total = count
        # GitHub caps filtered searches at 1,000. Reject a possibly clipped
        # result, short pages and pagination drift rather than guessing.
        batch = data['workflow_runs']
        require(count == total < 1000 and len(batch) == min(100, total - len(runs)))
        runs.extend(batch)
        if len(runs) == total:
            break
    require(len({number(r['id']) for r in runs}) == len({number(r['run_number']) for r in runs}) == total)
    for run in runs:
        require(run['workflow_id'] == live_id and run['event'] == 'workflow_run'
                and run['path'] == '.github/workflows/' + LIVE
                and re.fullmatch(r'NEXT live [0-9a-f]{40} [1-9][0-9]*/[1-9][0-9]*', run['display_title']))
    return runs


def newest(runs):
    latest = max(runs, key=lambda r: number(r['run_number']))
    start = timestamp(latest['run_started_at'])
    for other in runs:
        if other is latest:
            continue
        # Run numbers don't advance on rerun. Even a cancelled lower-number
        # attempt must have demonstrably finished before this attempt began.
        require(number(other['id']) != latest['id'] and number(other['run_number']) < latest['run_number']
                and number(other['run_attempt']) and other['status'] == 'completed' and other['conclusion']
                and timestamp(other['run_started_at']) <= timestamp(other['updated_at']) < start)
    return latest


class Gate:
    def __init__(self, event, env):
        repository(event['repository'])
        require(env['GITHUB_EVENT_NAME'] == 'workflow_run' and env['GITHUB_REPOSITORY'] == REPO
                and env['GITHUB_REF'] == 'refs/heads/master' and event['action'] == 'completed'
                and event['repository']['default_branch'] == 'master')
        self.stage = 'event'
        self.base = sha(env['GITHUB_SHA'])
        require(env['GITHUB_WORKFLOW_SHA'] == self.base)
        self.actor = (number(int(env['GITHUB_ACTOR_ID'])), env['GITHUB_ACTOR'], env['GITHUB_TRIGGERING_ACTOR'])
        self.live = (number(int(env['GITHUB_RUN_ID'])), number(int(env['GITHUB_RUN_ATTEMPT'])))
        candidate = self.candidate = event['workflow_run']
        self.key = run_identity(candidate)
        self.source = self.key[:2]
        self.head = candidate['head_sha']
        self.branch = candidate['head_branch']
        self.fork = candidate['head_repository']['id']
        require(self.branch and self.head != self.base and candidate['event'] == 'pull_request'
                and candidate['status'] == 'completed' and candidate['conclusion']
                and candidate['workflow_id'] == event['workflow']['id'] == CANDIDATE_ID
                and event['workflow']['path'] == candidate['path'] == '.github/workflows/' + CANDIDATE)
        # The candidate's title is an untrusted assertion only. Cross-check it
        # against GitHub's association AND the current pull and master ref.
        match = re.fullmatch(r'N1 ([1-9][0-9]{0,9}) ' + self.base + ' ' + self.head, candidate['display_title'])
        require(match)
        self.number = int(match[1])
        self.prefix = 'NEXT live ' + self.head + ' '
        self.title = self.prefix + '%d/%d' % self.source
        self.description = f'{VERSION} PR {self.number} candidate %d/%d live %d/%d' % (*self.source, *self.live)
        self.url = f'https://github.com/{REPO}/actions/runs/%d/attempts/%d' % self.live

    def validate_pr(self, pr):
        head, base = pr['head'], pr['base']
        require(number(pr['number']) == self.number and head['sha'] == self.head
                and head['ref'] == self.branch and head['repo']['id'] == self.fork
                and base['ref'] == 'master' and base['repo']['id'] == REPO_ID and base['sha'] == self.base)

    def bind(self, candidate):
        self.stage = 'pull binding'
        # GitHub can omit pull_requests for forks. Never guess based on a
        # branch name, actor, PR text or candidate-produced file. Reject an
        # ambiguous SHA even if a webhook happened to identify just one PR.
        pulls = github(f'/commits/{self.head}/pulls?per_page=100')
        require(len(pulls) < 100)
        open_heads = [pr for pr in pulls if pr['state'] == 'open' and pr['head']['sha'] == self.head]
        require(len(open_heads) == 1)
        self.validate_pr(open_heads[0])
        for run in (self.candidate, candidate):
            links = run['pull_requests']
            if not links:
                require(links == [] and self.fork != REPO_ID)
            else:
                require(len(links) == 1)
                self.validate_pr(links[0])
        pr = github(f'/pulls/{self.number}')
        self.validate_pr(pr)
        repository(pr['base']['repo'])
        require(pr['state'] == 'open' and pr['id'] == open_heads[0]['id']
                and github('/git/ref/heads/master')['object']['sha'] == self.base)

    def check_candidate(self, success):
        self.stage = 'candidate attempt'
        require(workflow(CANDIDATE, 'NEXT wheel qualification') == CANDIDATE_ID)
        candidate = github(f'/actions/runs/{self.source[0]}')
        require(run_identity(candidate) == self.key and candidate['status'] == 'completed'
                and candidate['conclusion'] == self.candidate['conclusion'])
        fresh(candidate['run_started_at'])
        fresh(candidate['updated_at'])
        # Include failures, queued runs, cancellations and same-SHA events.
        data = github(f'/actions/workflows/{CANDIDATE_ID}/runs?event=pull_request&head_sha={self.head}&per_page=100')
        runs = data['workflow_runs']
        require(0 < len(runs) == data['total_count'] <= 100)
        latest = newest(runs)
        require(run_identity(latest) == self.key and latest['status'] == 'completed'
                and latest['conclusion'] == candidate['conclusion'])
        require(latest['run_started_at'] == candidate['run_started_at']
                and latest['updated_at'] == candidate['updated_at'])
        if success:
            require(candidate['conclusion'] == 'success' and recipe(self.base) == recipe(self.head))
            data = github('/actions/runs/%d/attempts/%d/jobs?per_page=100' % self.source)
            require(data['total_count'] == len(data['jobs']) == 1)
            job = data['jobs'][0]
            require((job['run_id'], job['run_attempt']) == self.source and job['head_sha'] == self.head
                    and job['head_branch'] == self.branch and job['name'] == 'NEXT candidate contract'
                    and job['status'] == 'completed' and job['conclusion'] == 'success')
            fresh(job['completed_at'])
            steps = job['steps']
            require(all(s['status'] == 'completed' and s['conclusion'] == 'success' for s in steps))
            require(tuple(s['name'] for s in steps if s['name'] in STEPS) == STEPS)
        self.bind(candidate)

    def check_live(self):
        self.stage = 'live history'
        live_id = workflow(LIVE, 'Trusted NEXT read')
        runs = live_history(live_id)
        matching = [r for r in runs if r['display_title'].startswith(self.prefix)]
        require(0 < len(matching) <= 100)
        latest = newest(matching)
        self.stage = 'live attempt'
        # A lower-number rerun can be visible in run detail before the list.
        # Bound the fan-out and reject disagreement, including cancellation.
        for listed in matching:
            detail = github('/actions/runs/%d' % listed['id'])
            require(run_identity(detail) == run_identity(listed)
                    and all(detail[k] == listed[k] for k in ('status', 'conclusion', 'run_started_at')))
            if listed is not latest:
                require(detail['updated_at'] == listed['updated_at'])
        require(run_identity(latest)[:2] == self.live and latest['workflow_id'] == live_id
                and latest['event'] == 'workflow_run' and latest['path'] == '.github/workflows/' + LIVE
                and latest['display_title'] == self.title and latest['status'] == 'in_progress'
                and latest['conclusion'] is None
                and latest['head_sha'] == self.base and latest['head_branch'] == 'master'
                and latest['head_repository']['id'] == REPO_ID)
        require((latest['actor']['id'], latest['actor']['login'], latest['triggering_actor']['login']) == self.actor)
        fresh(latest['run_started_at'])

    def status(self):
        rows = github(f'/commits/{self.head}/statuses?per_page=100')
        return next((s for s in rows if s['context'].casefold() == CONTEXT), None)

    def verify(self, row, state):
        require(row and row['state'] == state and row['context'] == CONTEXT
                and row['description'] == self.description and row['target_url'] == self.url
                and identity(row['creator']) == (ACTIONS_BOT, 'github-actions[bot]', 'Bot'))
        fresh(row['created_at'])
        return number(row['id'])

    def current(self, success=True):
        self.check_live()
        self.check_candidate(success)
        self.stage = 'pending receipt'
        self.verify(self.status(), 'pending')

    def publish(self, state):
        require(state in ('pending', 'success', 'failure'))
        if state == 'pending':
            # Even an unsuccessful current attempt invalidates an older green.
            self.check_live()
            self.check_candidate(False)
        else:
            self.current(success=state == 'success')
        payload = {'context': CONTEXT, 'description': self.description, 'state': state, 'target_url': self.url}
        self.stage = 'status write'
        receipt = github(f'/statuses/{self.head}', payload)
        self.stage = 'status receipt'
        try:
            receipt_id = self.verify(receipt, state)
            require(self.verify(self.status(), state) == receipt_id)
            if state == 'success':
                self.check_live()
                self.check_candidate(True)
                self.stage = 'final receipt'
                require(self.verify(self.status(), state) == receipt_id)
        except Exception:
            if state == 'success':
                self.revoke(receipt, payload)
            raise

    def revoke(self, receipt, payload):
        # No compare-and-set. Even a malformed 201 may have written green.
        # Never infer its ID from history or retry an uncertain write. Only
        # a fresh, independent latest row may establish exact ownership.
        try:
            receipt_id = number(receipt['id'])
            latest = self.status()
            require(self.verify(latest, 'success') == receipt_id)
            # Missing response fields can be reconciled by ID, conflicting
            # claims about the creator or attempt cannot.
            for key in ('creator', 'context', 'description', 'target_url', 'state'):
                require(key not in receipt or receipt[key] == latest[key])
            failure = github(f'/statuses/{self.head}', dict(payload, state='failure'))
            require(self.verify(failure, 'failure') == self.verify(self.status(), 'failure'))
        except Exception:
            # Preserve the original gate error. No response details in logs.
            print('NEXT success revocation unconfirmed; manual reconciliation required')


def main(mode):
    gate = None
    try:
        gate = Gate(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes()), os.environ)
        if mode == 'current':
            gate.current()
        elif mode == 'finish':
            gate.publish('success' if os.environ.get('PROBE_RESULT') == 'success' else 'failure')
        else:
            require(mode == 'pending')
            gate.publish('pending')
    except Exception:
        print('NEXT evidence unavailable, stale or invalid at', gate.stage if gate else 'event')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
