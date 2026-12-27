#!/usr/bin/env python3
"""Guard the final source-only 3.1.3 manifest transition. Never uploads."""

import hashlib
import importlib.util
import os
from pathlib import Path
import re
import sys
from datetime import datetime, timedelta, timezone
import json

RECOVERY_SHA = "9e5bd268489793d3103757d9a923fd5504666adf8ebaf48f26deaf35d5bef52b"
GUARD_BASE = "ec7d2aa044c5f5a2f52ab9ddb1e2f011e7a5216e"
GUARD_BRANCH = "sdk27/guard-313-source"
FINAL_BRANCH = "sdk27/finish-313-source"
OLD_RUN = 52117825196
OLD_VERIFY = 161155453695
OLD_PUBLISH = 161155557973
OLD_RECONCILE = 161161473267
PRECHECK_WORKFLOW = 467366249
CANDIDATE_WINDOW = 1770


def load_recovery():
    path = Path(__file__).resolve().with_name("recover_pypi_313.py")
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != RECOVERY_SHA:
        raise ValueError("unexpected recovery helper")
    spec = importlib.util.spec_from_file_location("recover_pypi_313", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


r = load_recovery()
need = r.need
user = r.user


def when(value):
    need(
        type(value) is str and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|\+00:00)", value),
        "invalid UTC timestamp",
    )
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def within_candidate_window(merged, started):
    start = when(started)
    return start <= when(merged) < start + timedelta(seconds=CANDIDATE_WINDOW)


def validate_push_event(payload, sha):
    before = payload.get("before", "")
    need(
        re.fullmatch("[0-9a-f]{40}", before)
        and before not in ("0" * 40, sha, GUARD_BASE, r.INCIDENT)
        and payload.get("after") == sha
        and payload.get("ref") == "refs/heads/master"
        and all(payload.get(k) is False for k in ("forced", "created", "deleted")),
        "push event",
    )
    return before


def check_context():
    e = os.environ
    sha = e["GITHUB_SHA"]
    need(
        re.fullmatch("[0-9a-f]{40}", sha) and sha not in ("0" * 40, GUARD_BASE, r.INCIDENT),
        "publisher revision",
    )
    expected = {
        "GITHUB_REPOSITORY": r.REPO,
        "GITHUB_REPOSITORY_ID": str(r.original.REPO_ID),
        "GITHUB_REPOSITORY_OWNER_ID": str(r.original.ORG_ID),
        "GITHUB_REF": "refs/heads/master",
        "GITHUB_REF_NAME": "master",
        "GITHUB_REF_PROTECTED": "true",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_WORKFLOW_SHA": sha,
        "GITHUB_WORKFLOW_REF": r.REPO + "/" + r.original.WORKFLOW + "@refs/heads/master",
        "GITHUB_ACTOR": r.PROMOTER[0],
        "GITHUB_TRIGGERING_ACTOR": r.PROMOTER[0],
        "GITHUB_ACTOR_ID": str(r.PROMOTER[1]),
        "PYPI_PROMOTER_LOGIN": r.PROMOTER[0],
        "PYPI_PROMOTER_ID": str(r.PROMOTER[1]),
    }
    need(all(e.get(k) == v for k, v in expected.items()), "protected publisher context")
    payload = json.loads(Path(e["GITHUB_EVENT_PATH"]).read_bytes(), object_pairs_hook=r.pairs)
    return sha, validate_push_event(payload, sha)


GUARD_FILES = {
    r.original.WORKFLOW: "modified",
    "ci/finish_pypi_313.py": "added",
    "ci/test_finish_pypi_313.py": "added",
}
FINAL_FILES = {r.original.MANIFEST: "added"}


def guard_scope(files):
    need(files == GUARD_FILES, "guard scope")


def final_scope(files):
    need(files == FINAL_FILES, "manifest scope")


def check_pr_detail(pr, sha, base, branch, author, merger):
    need(
        pr["state"] == "closed"
        and pr["merged"] is True
        and pr["merge_commit_sha"] == sha
        and pr["commits"] == 1,
        "PR merge",
    )
    need(
        pr["base"]["ref"] == "master"
        and pr["base"]["sha"] == base
        and pr["head"]["ref"] == branch
        and pr["base"]["repo"]["id"] == pr["head"]["repo"]["id"] == r.original.REPO_ID,
        "PR binding",
    )
    need(user(pr["user"], author) and user(pr["merged_by"], merger), "PR authority")
    return when(pr["merged_at"])


def bound_pr(sha, base, branch, merger, scope):
    rows = r.obj("/commits/" + sha + "/pulls?per_page=100")
    need(len(rows) == 1, "ambiguous PR")
    row = rows[0]
    n = row["number"]
    need(type(n) is int and n > 133, "unexpected PR number")
    pr = r.obj("/pulls/" + str(n))
    merged = check_pr_detail(pr, sha, base, branch, r.PR_AUTHOR, merger)
    need(
        pr["number"] == n
        and row["state"] == "closed"
        and row["merge_commit_sha"] == sha
        and row["merged_at"] == pr["merged_at"]
        and user(row["user"], r.PR_AUTHOR),
        "PR records disagree",
    )
    for side in ("base", "head"):
        need(
            row[side]["repo"]["id"] == r.original.REPO_ID
            and all(row[side][k] == pr[side][k] for k in ("sha", "ref")),
            "PR ref drift",
        )
    commit = r.signed_commit(sha)
    need(
        [p["sha"] for p in commit["parents"]] == [base] and len(commit["files"]) == pr["changed_files"],
        "signed topology",
    )
    scope({x["filename"]: x["status"] for x in commit["files"]})
    head = pr["head"]["sha"]
    need(re.fullmatch("[0-9a-f]{40}", head) and head not in (base, sha), "invalid reviewed head")
    # The PR head is authored by the coordinator; GitHub signs the actual master squash.
    candidate = r.obj("/commits/" + head)
    need(
        candidate["sha"] == head
        and [p["sha"] for p in candidate["parents"]] == [base]
        and user(candidate["author"], r.PR_AUTHOR)
        and user(candidate["committer"], r.PR_AUTHOR)
        and candidate["commit"]["tree"]["sha"] == commit["commit"]["tree"]["sha"],
        "reviewed head, attribution or tree",
    )
    return pr, merged


def validate_old_incident():
    run = r.workflow_run(OLD_RUN, GUARD_BASE, r.PROMOTER, r.original.WORKFLOW, 467989917, "push")
    need(run["status"] == "completed" and run["conclusion"] == "failure", "prior recovery not terminal")
    expected = {
        "verify": (OLD_VERIFY, "success"),
        "publish": (OLD_PUBLISH, "failure"),
        "reconcile": (OLD_RECONCILE, "failure"),
    }
    jobs = r.jobs(OLD_RUN, GUARD_BASE, expected)
    need(
        {k: (v["id"], v["conclusion"]) for k, v in jobs.items()} == expected
        and jobs["publish"]["steps"] == [],
        "prior recovery executed or changed",
    )
    reviews = r.obj(f"/actions/runs/{OLD_RUN}/approvals")
    need(
        len(reviews) == 1
        and user(reviews[0]["user"], r.PR_AUTHOR)
        and reviews[0]["state"] == "rejected"
        and [(e["name"], e["id"]) for e in reviews[0]["environments"]] == [("pypi", 32096473874)],
        "no exact environment rejection",
    )


def live_status(head, number):
    rows = r.obj("/commits/" + head + "/statuses?per_page=100")
    need(len(rows) == 2 and rows[0]["id"] != rows[1]["id"], "ambiguous live statuses")
    green, pending = rows
    match = re.fullmatch(
        rf"next-read-v1 PR {number} candidate ([1-9][0-9]{{0,18}})/1 live ([1-9][0-9]{{0,18}})/1",
        green["description"],
    )
    need(match is not None, "receipt binding")
    candidate, live = map(int, match.groups())
    for row, state in ((green, "success"), (pending, "pending")):
        creator = row["creator"]
        need(
            row["context"] == "next/live-read"
            and row["state"] == state
            and row["description"] == green["description"]
            and row["target_url"] == f"https://github.com/{r.REPO}/actions/runs/{live}/attempts/1"
            and (creator["login"], creator["id"], creator["type"])
            == ("github-actions[bot]", 41898282, "Bot"),
            "untrusted live status",
        )
    need(when(pending["created_at"]) < when(green["created_at"]), "status order")
    return candidate, live, pending, green


def passed(run):
    need(
        run["status"] == "completed"
        and run["conclusion"] == "success"
        and when(run["run_started_at"]) <= when(run["updated_at"]),
        "incomplete verification run",
    )


def passed_job(job, required):
    steps = job["steps"]
    need(
        job["conclusion"] == "success"
        and required <= {x["name"] for x in steps}
        and all(x["status"] == "completed" and x["conclusion"] == "success" for x in steps),
        "missing, failed or skipped qualification step",
    )


def candidate_run(rid, head, base, number):
    run = r.obj(f"/actions/runs/{rid}")
    need(
        run["id"] == rid
        and run["workflow_id"] == 466967392
        and run["path"] == ".github/workflows/next-candidate.yml"
        and run["event"] == "pull_request"
        and run["run_attempt"] == 1
        and run["head_sha"] == head
        and run["head_branch"] == FINAL_BRANCH
        and run["repository"]["id"] == run["head_repository"]["id"] == r.original.REPO_ID
        and run["display_title"] == f"N1 {number} {base} {head}"
        and user(run["actor"], r.PR_AUTHOR)
        and user(run["triggering_actor"], r.PR_AUTHOR),
        "candidate identity",
    )
    passed(run)
    page = r.obj(f"/actions/runs/{rid}/attempts/1/jobs?per_page=100")
    need(page["total_count"] == len(page["jobs"]) == 1, "candidate roster")
    job = page["jobs"][0]
    need(
        job["run_id"] == rid
        and job["run_attempt"] == 1
        and job["head_sha"] == head
        and job["head_branch"] == FINAL_BRANCH
        and job["name"] == "NEXT candidate contract"
        and job["status"] == "completed",
        "candidate job",
    )
    passed_job(
        job,
        {
            "Verify exact candidate",
            "Build and install candidate wheel from sdist",
            "Exercise installed SDK against synthetic next-read-v1",
        },
    )
    return run


def preflight(guard_sha, merged, live):
    # GitHub does not expose dispatch inputs on a run record. Also require the
    # coordinator's independent exact PR/head/base log review before the squash.
    listing = r.obj(
        f"/actions/workflows/{PRECHECK_WORKFLOW}/runs?event=workflow_dispatch&head_sha={guard_sha}&per_page=100"
    )
    need(listing["total_count"] == len(listing["workflow_runs"]) == 1, "missing or ambiguous preflight")
    rid = listing["workflow_runs"][0]["id"]
    need(type(rid) is int and rid > 0, "preflight id")
    run = r.workflow_run(
        rid,
        guard_sha,
        r.PR_AUTHOR,
        ".github/workflows/next-preflight.yml",
        PRECHECK_WORKFLOW,
        "workflow_dispatch",
    )
    passed(run)
    need(
        when(live["updated_at"]) <= when(run["run_started_at"]) <= when(run["updated_at"]) <= merged,
        "preflight order",
    )
    jobs = r.jobs(rid, guard_sha, {"admission", "verify"})
    passed_job(jobs["admission"], {"Run echo 'Trusted master admitted; no provider access requested.'"})
    passed_job(jobs["verify"], {"Verify reviewed evidence from trusted master"})
    return run


def on_time(pr, guard_sha, guard_merged):
    head = pr["head"]["sha"]
    number = pr["number"]
    merged = when(pr["merged_at"])
    cid, lid, pending, green = live_status(head, number)
    cand = candidate_run(cid, head, guard_sha, number)
    # Compare the immutable merge time to candidate start. A later environment
    # review cannot revive a late merge or invalidate an on-time one.
    need(
        guard_merged <= when(cand["run_started_at"])
        and within_candidate_window(pr["merged_at"], cand["run_started_at"]),
        "candidate expired or wrong chronology",
    )
    live = r.workflow_run(
        lid, guard_sha, r.PR_AUTHOR, ".github/workflows/next-live.yml", 467033231, "workflow_run"
    )
    passed(live)
    need(
        live["display_title"] == f"NEXT live {head} {cid}/1"
        and when(cand["updated_at"]) <= when(live["run_started_at"]),
        "live run binding",
    )
    jobs = r.jobs(lid, guard_sha, {"begin", "probe", "finish"})
    passed_job(jobs["probe"], {"Validate successful candidate attempt", "Fixed authenticated NEXT reads"})
    for label, step, status in [
        ("begin", "Publish pending on verified PR head", pending),
        ("finish", "Finalize verified PR status", green),
    ]:
        passed_job(jobs[label], {step})
        (reporter,) = [s for s in jobs[label]["steps"] if s["name"] == step]
        need(
            when(live["run_started_at"])
            <= when(reporter["started_at"])
            <= when(status["created_at"])
            <= when(reporter["completed_at"])
            <= when(live["updated_at"]),
            "receipt outside reporting step",
        )
    preflight(guard_sha, merged, live)


def gate(manifest, dest=None):
    sha, guard_sha = check_context()
    m = r.original.load(manifest)
    need(
        hashlib.sha256(manifest.read_bytes()).hexdigest() == r.MANIFEST_SHA
        and m["version"] == "3.1.3"
        and m["commit"] == r.SOURCE
        and m["release_id"] == r.RELEASE,
        "original manifest",
    )
    rid = os.environ["GITHUB_RUN_ID"]
    need(
        re.fullmatch("[1-9][0-9]{0,18}", rid) and int(rid) not in (OLD_RUN, r.INCIDENT_RUN),
        "publisher run id",
    )
    r.workflow_run(int(rid), sha, r.PROMOTER, r.original.WORKFLOW, 467989917, "push")
    repo = r.obj("")
    need(
        repo["id"] == r.original.REPO_ID
        and repo["full_name"] == r.REPO
        and repo["owner"]["id"] == r.original.ORG_ID
        and repo["default_branch"] == "master"
        and repo["fork"] is False,
        "repository",
    )
    r.protected_master(sha)
    guard, guard_merged = bound_pr(guard_sha, GUARD_BASE, GUARD_BRANCH, r.PR_AUTHOR, guard_scope)
    final, merged = bound_pr(sha, guard_sha, FINAL_BRANCH, r.MERGER, final_scope)
    need(guard["number"] < final["number"] and guard_merged < merged, "merge order")
    on_time(final, guard_sha, guard_merged)
    validate_old_incident()
    r.incident()
    r.qualify(m)
    asset = r.source_bytes(m)
    r.wheel_only(m)
    r.protected_master(sha)
    if dest is not None:
        r.stage(dest, asset, m)


def main(argv):
    need((len(argv) == 3 and argv[1] == "verify") or (len(argv) == 4 and argv[1] == "stage"), "usage")
    gate(Path(argv[2]), Path(argv[3]) if len(argv) == 4 else None)
    print(
        "Verified final source-only transition" + ("; source staged" if len(argv) == 4 else "; no staging")
    )


if __name__ == "__main__":
    try:
        main(sys.argv)
    except r.Refusal as exc:
        sys.exit("finish refused: " + str(exc))
    except Exception as exc:
        sys.exit("finish refused: " + type(exc).__name__)
