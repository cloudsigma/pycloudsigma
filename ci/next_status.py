"""GitHub-only control plane. Never reads QA credentials or imports the SDK."""
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci.next_contract import VERSION

REPO = 'cloudsigma/pycloudsigma'
CONTEXT = 'next/live-read'
WORKFLOW = 'next-live.yml'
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


class Gate:
    def __init__(self, event, env, waiting=False):
        target = 'pull_request' if waiting else 'pull_request_target'
        require(env['GITHUB_EVENT_NAME'] == target and env['GITHUB_REPOSITORY'] == REPO)
        require(event['repository']['full_name'] == REPO and event['repository']['default_branch'] == 'master')
        action = event['action']
        require(action in ('opened', 'synchronize', 'reopened') or
                (action == 'edited' and 'base' in event['changes']))
        self.number = event['number']
        require(type(self.number) is int and self.number > 0)
        pr = event['pull_request']
        self.head = pr['head']['sha']
        self.base = pr['base']['sha']
        for sha in (self.head, self.base):
            require(re.fullmatch('[0-9a-f]{40}', sha))
        self.validate(pr)
        if not waiting:
            require(env['GITHUB_SHA'] == self.base and env['GITHUB_REF'] == 'refs/heads/master')
        self.run = (int(env['GITHUB_RUN_ID']), int(env['GITHUB_RUN_ATTEMPT']))
        self.prefix = f'NEXT PR {self.number} '
        self.title = self.prefix + self.head + ' ' + pr['updated_at']

    def validate(self, pr):
        require(pr['number'] == self.number and pr['state'] == 'open' and pr['head']['sha'] == self.head
                and pr['base']['repo']['full_name'] == REPO and pr['base']['ref'] == 'master'
                and pr['base']['sha'] == self.base)

    def latest(self):
        # Include queued, cancelled and failed runs. Never fall back to an older
        # green run, even on a new event for the very same commit or a rerun.
        data = github(f'/actions/workflows/{WORKFLOW}/runs?event=pull_request_target&per_page=100&exclude_pull_requests=true')
        runs = [r for r in data['workflow_runs'] if r['display_title'].startswith(self.prefix)]
        if not runs:
            return None
        run = max(runs, key=lambda r: r['run_number'])
        require(run['event'] == 'pull_request_target' and run['path'] == '.github/workflows/' + WORKFLOW)
        return run

    def status(self):
        rows = github(f'/commits/{self.head}/statuses?per_page=100')
        return next((s for s in rows if s['context'] == CONTEXT), None)

    def matches(self, row, state, identity):
        run, attempt = identity
        return (row is not None and row['state'] == state and row['description'] == VERSION
                and row['creator']['id'] == ACTIONS_BOT and row['context'] == CONTEXT
                and row['target_url'] == f'https://github.com/{REPO}/actions/runs/{run}/attempts/{attempt}')

    def current(self):
        run = self.latest()
        require(run and run['display_title'] == self.title and run['status'] == 'in_progress'
                and (run['id'], run['run_attempt']) == self.run)
        self.validate(github(f'/pulls/{self.number}'))

    def publish(self, state):
        require(state in ('pending', 'success', 'failure'))
        if state != 'pending':
            require(self.matches(self.status(), 'pending', self.run))
        self.current()
        run, attempt = self.run
        payload = {'context': CONTEXT, 'description': VERSION, 'state': state,
                   'target_url': f'https://github.com/{REPO}/actions/runs/{run}/attempts/{attempt}'}
        receipt = github(f'/statuses/{self.head}', payload)
        require(self.matches(receipt, state, self.run))
        require(self.status()['id'] == receipt['id'])

    def ready(self, now):
        run = self.latest()
        if not run or run['display_title'] != self.title or run['status'] != 'completed':
            return False
        require(run['conclusion'] == 'success')
        row = self.status()
        require(self.matches(row, 'success', (run['id'], run['run_attempt'])))
        observed = datetime.strptime(row['created_at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        require(-30 <= (now - observed).total_seconds() <= 1800)
        self.validate(github(f'/pulls/{self.number}'))
        # Compare stable fields, not ancillary API data like updated user profiles.
        latest = self.latest()
        require(latest and all(latest[k] == run[k] for k in
                               ('id', 'run_attempt', 'status', 'conclusion', 'display_title')))
        require(self.status()['id'] == row['id'])
        return True

    def wait(self):
        for _ in range(60):
            if self.ready(datetime.now(timezone.utc)):
                print(VERSION, 'confirmed for this PR event')
                return
            time.sleep(10)
        raise TimeoutError


def main(mode):
    try:
        gate = Gate(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes()), os.environ,
                    waiting=mode == 'wait')
        if mode == 'wait':
            gate.wait()
        elif mode == 'current':
            gate.current()
            require(gate.matches(gate.status(), 'pending', gate.run))
        elif mode == 'finish':
            gate.publish('success' if os.environ.get('PROBE_RESULT') == 'success' else 'failure')
        else:
            require(mode == 'pending')
            gate.publish('pending')
    except Exception:
        print('NEXT evidence unavailable, stale or invalid')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
