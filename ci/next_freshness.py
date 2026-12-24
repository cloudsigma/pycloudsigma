"""Operator-side NEXT merge preflight. Run from reviewed, isolated trusted code only."""
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import http.client
import json
import os
from pathlib import Path
import re
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci.next_status import (ACTIONS_BOT, CANDIDATE, CANDIDATE_ID, CONTEXT, LIVE, REPO,
                            REPO_ID, STEPS, VERSION, identity, live_history, newest,
                            number, recipe, repository, require, run_identity, sha,
                            timestamp, workflow)

COORDINATOR = (8023624, 'rjcloudsigma', 'User')
LIVE_ID = 467033231
CONTRACT = 'NEXT candidate contract'
SKEW = timedelta(seconds=30)
LOAD = 'Load trusted master helpers'
CANDIDATE_STEPS = {CONTRACT: (*STEPS, 'Post Set up candidate Python', 'Post Checkout exact candidate')}
LIVE_STEPS = {
    'begin': (LOAD, 'Publish pending on verified PR head'),
    'probe': (LOAD, 'Validate successful candidate attempt', 'Fixed authenticated NEXT reads'),
    'finish': (LOAD, 'Finalize verified PR status'),
}


def now():
    return datetime.now(timezone.utc)


def get(path):
    # No generic request method, payload, redirect, user-selected host or PR files.
    conn = http.client.HTTPSConnection('api.github.com', timeout=15)
    try:
        headers = {'Cache-Control': 'no-cache', 'User-Agent': 'next-freshness',
                   'Accept': 'application/vnd.github+json'}
        # Absence selects anonymous public reads; never retry failed authentication.
        if 'GH_TOKEN' in os.environ:
            token = os.environ['GH_TOKEN']
            require(re.fullmatch('[A-Za-z0-9_.-]+', token))
            headers['Authorization'] = 'Bearer ' + token
        conn.request('GET', '/repos/' + REPO + path, headers=headers)
        response = conn.getresponse()
        require(response.status == 200 and response.getheader('Retry-After') is None)
        remaining = response.getheader('X-RateLimit-Remaining')
        require(remaining is None or re.fullmatch('[1-9][0-9]*', remaining))
        server = parsedate_to_datetime(response.getheader('Date'))
        require(abs(now() - server) <= SKEW)
        raw = response.read(4_000_001)
        require(len(raw) <= 4_000_000)
        return json.loads(raw)
    finally:
        conn.close()


def success(row):
    require(row['status'] == 'completed' and row['conclusion'] == 'success')


def latest(runs, wid, path, event, revision, actor):
    require(0 < len(runs) <= 100)
    for field in ('id', 'run_number'):
        require(len({number(r[field]) for r in runs}) == len(runs))
    selected = newest(runs)
    # Check lower-number reruns too: list visibility can lag run detail.
    for row in runs:
        require(row['workflow_id'] == wid and row['path'] == '.github/workflows/' + path
                and row['event'] == event and (wid == LIVE_ID or row['head_sha'] == revision))
        detail = get('/actions/runs/%d' % number(row['id']))
        require(run_identity(detail) == run_identity(row)
                and all(detail[k] == row[k] for k in ('status', 'conclusion', 'run_started_at', 'updated_at')))
        if row is selected:
            result = detail
    success(result)
    require(result['head_sha'] == revision and identity(result['actor']) == actor
            and identity(result['triggering_actor']) == actor)
    return result


def jobs(run, expected):
    key = number(run['id']), number(run['run_attempt'])
    data = get('/actions/runs/%d/attempts/%d/jobs?per_page=100' % key)
    rows = data['jobs']
    require(len(rows) == number(data['total_count']) == len(expected)
            and len({number(j['id']) for j in rows}) == len(rows)
            and {j['name'] for j in rows} == expected.keys())
    ordered = {j['name']: j for j in rows}
    end = timestamp(run['run_started_at'])
    for name, required in expected.items():
        job = ordered[name]
        success(job)
        require((number(job['run_id']), number(job['run_attempt'])) == key
                and job['head_sha'] == run['head_sha'] and job['head_branch'] == run['head_branch'])
        require(end <= timestamp(job['started_at']))
        end = timestamp(job['started_at'])
        steps = job['steps']
        require(tuple(s['name'] for s in steps) == ('Set up job', *required, 'Complete job'))
        for step in steps:
            success(step)
            require(end <= timestamp(step['started_at']) <= timestamp(step['completed_at']))
            end = timestamp(step['completed_at'])
        require(end <= timestamp(job['completed_at']))
        end = timestamp(job['completed_at'])
    require(end <= timestamp(run['updated_at']))
    return ordered


def receipts(pr, head, candidate, live, live_jobs):
    source = '%d/%d' % (candidate['id'], candidate['run_attempt'])
    target = '%d/attempts/%d' % (live['id'], live['run_attempt'])
    description = f'{VERSION} PR {pr} candidate {source} live {live["id"]}/{live["run_attempt"]}'
    rows = get(f'/commits/{head}/statuses?per_page=100')
    require(len(rows) < 100 and all(s['context'].casefold() != CONTRACT.casefold() for s in rows))
    matching = [s for s in rows if s['context'].casefold() == CONTEXT]
    require(len(matching) >= 2 and len({number(s['id']) for s in matching}) == len(matching))
    green, pending = matching[:2]
    for row, state, job in ((green, 'success', 'finish'), (pending, 'pending', 'begin')):
        require(row['context'] == CONTEXT and row['state'] == state and row['description'] == description
                and row['target_url'] == f'https://github.com/{REPO}/actions/runs/{target}'
                and identity(row['creator']) == (ACTIONS_BOT, 'github-actions[bot]', 'Bot'))
        step = live_jobs[job]['steps'][-2]
        require(timestamp(step['started_at']) <= timestamp(row['created_at']) <= timestamp(step['completed_at']))
    require(timestamp(pending['created_at']) < timestamp(green['created_at']))
    for old in matching[2:]:
        require(old['description'] != description and timestamp(old['created_at']) < timestamp(pending['created_at']))
    combined = get(f'/commits/{head}/status?per_page=100')
    require(combined['sha'] == head and combined['state'] == 'success'
            and len(combined['statuses']) == combined['total_count'] < 100)
    current, = [s for s in combined['statuses'] if s['context'].casefold() == CONTEXT]
    require(all(current[k] == green[k] for k in ('context', 'state', 'id', 'description', 'target_url', 'created_at')))
    return green['id'], pending['id']


def checks(head, merge, job):
    data = get(f'/commits/{head}/check-runs?filter=latest&per_page=100')
    rows = data['check_runs']
    require(len(rows) == number(data['total_count']) < 100)
    for row in rows:
        success(row)
        require(row['head_sha'] == head and row['name'].casefold() != CONTEXT)
    check, = [r for r in rows if r['name'].casefold() == CONTRACT.casefold()]
    require(check['name'] == CONTRACT and check['app']['id'] == 15368 and check['app']['slug'] == 'github-actions'
            and number(check['id']) == job['id'] and check['url'] == job['check_run_url'])
    # Don't silently accept a different rollup on the synthetic merge commit.
    other = get(f'/commits/{merge}/check-runs?per_page=100')
    require(other['total_count'] == 0 and other['check_runs'] == []
            and get(f'/commits/{merge}/statuses?per_page=100') == [])


def inspect(pr, head, base, login):
    repo = get('')
    repository(repo)
    require(repo['default_branch'] == 'master')
    pull = get(f'/pulls/{pr}')
    repository(pull['base']['repo'])
    repository(pull['head']['repo'])
    actor = identity(pull['user'])
    require(actor == COORDINATOR and actor[1] == login and pull['state'] == 'open' and pull['draft'] is False
            and pull['mergeable'] is True and pull['mergeable_state'] == 'clean')
    branch = pull['head']['ref']
    require(branch and branch != 'master')
    merge = sha(pull['merge_commit_sha'])
    # The commit-list endpoint returns metadata, unlike the single-commit
    # endpoint which may return the PR's file patches.
    commit, = get(f'/commits?sha={head}&per_page=1')
    require(commit['sha'] == head and identity(commit['author']) == actor == identity(commit['committer']))
    merged = get(f'/git/commits/{merge}')
    require(merged['sha'] == merge and [p['sha'] for p in merged['parents']] == [base, head]
            and sha(merged['tree']['sha']) == commit['commit']['tree']['sha'])
    require(workflow(CANDIDATE, 'NEXT wheel qualification', read=get) == CANDIDATE_ID
            and workflow(LIVE, 'Trusted NEXT read', read=get) == LIVE_ID)
    require(recipe(base, read=get) == recipe(head, read=get))
    data = get(f'/actions/workflows/{CANDIDATE_ID}/runs?event=pull_request&head_sha={head}&per_page=100')
    runs = data['workflow_runs']
    require(len(runs) == number(data['total_count']))
    candidate = latest(runs, CANDIDATE_ID, CANDIDATE, 'pull_request', head, actor)
    require(candidate['head_branch'] == branch and candidate['head_repository']['id'] == REPO_ID
            and candidate['display_title'] == f'N1 {pr} {base} {head}')
    associated = get(f'/commits/{head}/pulls?per_page=100')
    require(len(associated) < 100)
    linked, = [p for p in associated if p['state'] == 'open' and p['head']['sha'] == head]
    listed, = [r for r in runs if r['id'] == candidate['id']]
    for row in (pull, linked, single_link(listed), single_link(candidate)):
        require(number(row['number']) == pr and number(row['id']) == pull['id']
                and row['base']['sha'] == base and row['base']['ref'] == 'master'
                and row['head']['sha'] == head and row['head']['ref'] == branch
                and row['base']['repo']['id'] == row['head']['repo']['id'] == REPO_ID)
    prefix = f'NEXT live {head} '
    history = [r for r in live_history(LIVE_ID, read=get) if r['display_title'].startswith(prefix)]
    live = latest(history, LIVE_ID, LIVE, 'workflow_run', base, actor)
    require(live['head_branch'] == 'master' and live['head_repository']['id'] == REPO_ID
            and live['display_title'] == prefix + '%d/%d' % (candidate['id'], candidate['run_attempt'])
            and timestamp(candidate['updated_at']) <= timestamp(live['run_started_at']))
    contract = jobs(candidate, CANDIDATE_STEPS)[CONTRACT]
    live_jobs = jobs(live, LIVE_STEPS)
    checks(head, merge, contract)
    require(get('/git/ref/heads/master')['object']['sha'] == base)
    statuses = receipts(pr, head, candidate, live, live_jobs)
    start = timestamp(candidate['run_started_at'])
    expires = start + timedelta(minutes=30)
    require(timestamp(live['updated_at']) <= now() < expires - SKEW)
    return (pull['id'], actor, merge, candidate, live, contract, live_jobs, statuses, expires)


def single_link(run):
    link, = run['pull_requests']
    return link


def main(args):
    try:
        raw, head, base, login = args
        require(re.fullmatch('[1-9][0-9]{0,9}', raw) and sha(head) != sha(base)
                and login == COORDINATOR[1])
        first = inspect(int(raw), head, base, login)
        require(first == inspect(int(raw), head, base, login) and now() < first[-1] - SKEW)
        print('NEXT verified PR', raw, 'head', head, 'base', base, 'expires', first[-1].isoformat(),
              'stop-before', (first[-1] - SKEW).isoformat())
        return 0
    except Exception:
        print('NEXT blocked: missing, changed, conflicting or stale evidence', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
