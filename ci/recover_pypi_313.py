#!/usr/bin/env python3
"""One signed successor to #132 may stage its missing source archive. No upload API."""

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys

REPO = "cloudsigma/pycloudsigma"
API = "https://api.github.com/repos/" + REPO
INCIDENT = "ebe83b1f41d503f4c432382d0b035a7e05aa1016"
SOURCE = "b2607c8d94bf4c1b4b1cd99210c0a632e96e4e16"
INCIDENT_RUN = 52097798720
RELEASE = 499437200
TAG_OBJECT = "f0c5ef2ca13608c14d6c3dab54011bbd5bc6746e"
MANIFEST_SHA = "2b63cca34ecd2485939374a560b26dadac901de65ee7d0f3e19704fa397d4cfd"
HELPER_SHA = "5154f96152b2b23cee0bd995a7211b58c4800cc741e260164496db05e630cc9d"
SDIST_SHA = "2b78faaa1a38451d1e3f75bf32bb13a86cb576305816f54dcf1ad1d3f2a5d8f1"
PROVENANCE_SHA = "10985ce48deb2f4eecc638d4c1c4f659372207a5b13237fca8f622f29e726e3b"
WHEEL_SHA = "b3f5039bc357024d6a72d0a1f28b63e6a67573920cbb95eda517a768f3cedd44"
ASSET_ID = 951690677
PROMOTER = ("snowcrash-cs", 258657445)
MERGER = PROMOTER
PR_AUTHOR = ("rjcloudsigma", 8023624)

WHEEL = "cloudsigma-3.1.3-py3-none-any.whl"
SDIST = "cloudsigma-3.1.3.tar.gz"
TAG = "v3.1.3"
OLD_HEAD = "278dd4e30f319ba0b0908eb564d1926e2e6ddb9f"
PRIOR_SHA = "810fdf4598d166f52d35e9bdfb917537f44699505704eea0d8a67bbc44969db8"


def load_original():
    path = Path(__file__).resolve().with_name("release_pypi.py")
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != HELPER_SHA:
        raise ValueError("unexpected release verifier")
    spec = importlib.util.spec_from_file_location("release_pypi", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


original = load_original()
Refusal = original.Refusal
need = original.need
pairs = original.pairs


def obj(path):
    return original.obj(API + path)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def user(row, who):
    return (row["login"], row["id"], row["type"]) == (*who, "User")


def validate_event(payload, sha):
    need(
        payload.get("ref") == "refs/heads/master"
        and payload.get("before") == INCIDENT
        and payload.get("after") == sha
        and payload.get("forced") is False
        and payload.get("deleted") is False
        and payload.get("created") is False,
        "push event",
    )


def validate_pr_scope(files):
    expected = {
        ".github/workflows/pypi-release.yml": "modified",
        "releases/pypi/final.json": "removed",
        "ci/recover_pypi_313.py": "added",
        "ci/test_recover_pypi_313.py": "added",
    }
    need(files == expected, "recovery scope")


def validate_asset(data):
    need(len(data) == 51364 and hashlib.sha256(data).hexdigest() == SDIST_SHA, "original source bytes")
    return data


def check_context():
    e = os.environ
    expected = {
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_REPOSITORY_ID": "10505964",
        "GITHUB_REPOSITORY_OWNER_ID": "2410618",
        "GITHUB_REF": "refs/heads/master",
        "GITHUB_REF_NAME": "master",
        "GITHUB_REF_PROTECTED": "true",
        "GITHUB_WORKFLOW_REF": REPO + "/.github/workflows/pypi-release.yml@refs/heads/master",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_EVENT_NAME": "push",
    }
    need(all(e.get(k) == v for k, v in expected.items()), "runner context")
    sha = e.get("GITHUB_SHA", "")
    need(re.fullmatch("[0-9a-f]{40}", sha) and e.get("GITHUB_WORKFLOW_SHA") == sha, "workflow SHA")
    need(
        e.get("GITHUB_ACTOR") == e.get("GITHUB_TRIGGERING_ACTOR") == PROMOTER[0]
        and e.get("GITHUB_ACTOR_ID") == str(PROMOTER[1]),
        "promoter actor",
    )
    need(
        e.get("PYPI_PROMOTER_LOGIN") == PROMOTER[0] and e.get("PYPI_PROMOTER_ID") == str(PROMOTER[1]),
        "promoter variables",
    )
    p = json.loads(Path(e["GITHUB_EVENT_PATH"]).read_bytes(), object_pairs_hook=original.pairs)
    validate_event(p, sha)
    return sha


def check_pr(pr, recovery=False):
    need(
        pr["state"] == "closed"
        and pr["merged_at"]
        and pr["base"]["ref"] == "master"
        and pr["base"]["repo"]["id"] == original.REPO_ID,
        "PR identity",
    )
    need(user(pr["user"], PR_AUTHOR) and user(pr["merged_by"], MERGER), "PR author or merger")
    need(pr["merge_commit_sha"] == (os.environ["GITHUB_SHA"] if recovery else INCIDENT), "PR merge")


def associated_pr(sha, base):
    # The association endpoint omits merged_by; bind the detailed record to it.
    candidates = obj("/commits/" + sha + "/pulls?per_page=100")
    need(len(candidates) == 1, "ambiguous PR")
    row = candidates[0]
    n = row["number"]
    need(type(n) is int and n > 0, "PR number")
    pr = obj("/pulls/" + str(n))
    check_pr(pr, recovery=sha != INCIDENT)
    need(
        pr["merged"] is True
        and pr["commits"] == 1
        and pr["number"] == n
        and row["state"] == "closed"
        and row["merged_at"] == pr["merged_at"]
        and row["merge_commit_sha"] == sha
        and user(row["user"], PR_AUTHOR),
        "PR records disagree",
    )
    for key in ("head", "base"):
        need(
            row[key]["repo"]["id"] == pr[key]["repo"]["id"] == original.REPO_ID
            and row[key]["ref"] == pr[key]["ref"]
            and row[key]["sha"] == pr[key]["sha"],
            "PR head/base drift",
        )
    need(pr["base"]["sha"] == base, "unexpected PR parent")
    if sha == INCIDENT:
        need(n == 132 and pr["changed_files"] == 1 and pr["head"]["sha"] == OLD_HEAD, "incident PR")
    else:
        need(
            n > 132 and pr["changed_files"] == 4 and pr["head"]["ref"] == "sdk27/recover-313-source",
            "unexpected recovery PR",
        )
    return pr["head"]["sha"]


def signed_commit(sha):
    record = obj("/commits/" + sha)
    v = record["commit"]["verification"]
    need(
        record["sha"] == sha and v["verified"] is True and v["reason"] == "valid", "unsigned or wrong commit"
    )
    return record


def protected_master(sha):
    br = obj("/branches/master")
    need(
        br["name"] == "master" and br["protected"] is True and br["commit"]["sha"] == sha,
        "protected master moved",
    )


def recovery_commit(sha):
    repo = obj("")
    need(
        repo["id"] == original.REPO_ID
        and repo["full_name"] == REPO
        and repo["owner"]["id"] == original.ORG_ID
        and repo["default_branch"] == "master"
        and repo["fork"] is False,
        "repository",
    )
    protected_master(sha)
    commit = signed_commit(sha)
    need(
        [p["sha"] for p in commit["parents"]] == [INCIDENT] and len(commit["files"]) == 4,
        "recovery topology",
    )
    validate_pr_scope({x["filename"]: x["status"] for x in commit["files"]})
    head = associated_pr(sha, INCIDENT)
    need(re.fullmatch("[0-9a-f]{40}", head) and head != sha, "unexpected recovery head")
    branch = obj("/commits/" + head)
    need(
        branch["sha"] == head
        and [x["sha"] for x in branch["parents"]] == [INCIDENT]
        and branch["commit"]["tree"]["sha"] == commit["commit"]["tree"]["sha"],
        "reviewed tree mismatch",
    )


def workflow_run(rid, sha, who, path, workflow_id, event):
    run = obj("/actions/runs/" + str(rid))
    need(
        run["id"] == rid
        and run["workflow_id"] == workflow_id
        and run["path"] == path
        and run["event"] == event
        and run["run_attempt"] == 1
        and run["head_sha"] == sha
        and run["head_branch"] == "master"
        and run["repository"]["id"] == run["head_repository"]["id"] == original.REPO_ID
        and user(run["actor"], who)
        and user(run["triggering_actor"], who),
        "workflow identity",
    )
    return run


def jobs(rid, sha, names):
    page = obj(f"/actions/runs/{rid}/attempts/1/jobs?per_page=100")
    rows = page["jobs"]
    need(
        len(rows) == page["total_count"] == len(names) and {j["name"] for j in rows} == set(names),
        "job inventory",
    )
    need(
        all(
            j["run_id"] == rid
            and j["run_attempt"] == 1
            and j["head_sha"] == sha
            and j["head_branch"] == "master"
            and j["status"] == "completed"
            for j in rows
        ),
        "job identity",
    )
    return {j["name"]: j for j in rows}


def incident():
    old = signed_commit(INCIDENT)
    need(
        [p["sha"] for p in old["parents"]] == [SOURCE]
        and [(x["filename"], x["status"]) for x in old["files"]] == [(original.MANIFEST, "added")],
        "incident ancestry",
    )
    associated_pr(INCIDENT, SOURCE)
    run = workflow_run(INCIDENT_RUN, INCIDENT, PROMOTER, original.WORKFLOW, 467989917, "push")
    need(run["status"] == "completed" and run["conclusion"] == "failure", "incident attempt")
    expected = {
        "verify": (161091429904, "success"),
        "publish": (161091521251, "failure"),
        "reconcile": (161092787494, "failure"),
    }
    actual = jobs(INCIDENT_RUN, INCIDENT, expected)
    need({k: (j["id"], j["conclusion"]) for k, j in actual.items()} == expected, "incident jobs")
    steps = actual["publish"]["steps"]
    need(
        [(s["name"], s["conclusion"]) for s in steps]
        == [
            ("Set up job", "success"),
            ("Recheck exact source and original release files after approval", "success"),
            ("Publish verified wheel", "success"),
            ("Require exact wheel-only state and rehash the sdist", "failure"),
            ("Publish verified source distribution", "skipped"),
            ("Post Publish verified wheel", "success"),
            ("Complete job", "success"),
        ],
        "incident was not the known wheel-only stop",
    )


def qualify(m):
    signed_commit(SOURCE)
    ref = obj("/git/ref/tags/" + TAG)
    need(
        ref["ref"] == "refs/tags/" + TAG
        and ref["object"]["type"] == "tag"
        and ref["object"]["sha"] == TAG_OBJECT,
        "tag moved",
    )
    tag = obj("/git/tags/" + TAG_OBJECT)
    need(
        tag["sha"] == TAG_OBJECT
        and tag["tag"] == TAG
        and tag["object"]["type"] == "commit"
        and tag["object"]["sha"] == SOURCE
        and tag["verification"]["verified"] is True
        and tag["verification"]["reason"] == "valid",
        "tag signature",
    )
    for key, pin in m["qualification"].items():
        path, wid, event = original.QUALIFIERS[key]
        rid = pin["run_id"]
        run = workflow_run(rid, SOURCE, PR_AUTHOR, path, wid, event)
        need(run["status"] == "completed" and run["conclusion"] == "success", "source qualification")
        required = original.JOB_STEPS[key]
        for name, job in jobs(rid, SOURCE, required).items():
            need(
                job["conclusion"] == "success"
                and required[name] <= {step["name"] for step in job["steps"]}
                and all(step["conclusion"] == "success" for step in job["steps"]),
                "qualification steps",
            )


def source_bytes(m):
    release = obj("/releases/" + str(RELEASE))
    need(
        release["id"] == RELEASE
        and release["tag_name"] == TAG
        and release["target_commitish"] == SOURCE
        and release["draft"] is False
        and release["prerelease"] is False
        and release["published_at"]
        and user(release["author"], PR_AUTHOR),
        "release identity",
    )
    need(
        len(release["assets"]) == 2 and {a["name"] for a in release["assets"]} == set(m["assets"]),
        "release inventory",
    )
    for a in release["assets"]:
        pin = m["assets"][a["name"]]
        need(
            a["id"] == pin["id"]
            and a["size"] == pin["size"]
            and a["state"] == "uploaded"
            and a["digest"] == "sha256:" + pin["sha256"]
            and user(a["uploader"], PR_AUTHOR),
            "release asset drift",
        )
    return validate_asset(
        original.get(
            API + "/releases/assets/" + str(ASSET_ID), 51364, "application/octet-stream", asset=True
        )
    )


def wheel_only(m):
    # This includes project JSON, Simple, version JSON, origin, size, hash and actual bytes.
    original.public_state(m, "wheel")
    project = original.obj("https://pypi.org/pypi/cloudsigma/json")
    rows = [f for items in project["releases"].values() for f in items]
    historical = {x["filename"]: x["digests"]["sha256"] for x in rows if x["filename"] != WHEEL}
    need(
        len(rows) == 14
        and len(historical) == 13
        and digest(historical) == PRIOR_SHA
        and project["info"]["version"] == "3.1.3",
        "historical inventory changed",
    )
    doc = original.obj("https://pypi.org/integrity/cloudsigma/3.1.3/" + WHEEL + "/provenance")
    need(doc["version"] == 1 and len(doc["attestation_bundles"]) == 1, "provenance inventory")
    bundle = doc["attestation_bundles"][0]
    pub = bundle["publisher"]
    need(
        pub["kind"] == "GitHub"
        and pub["repository"] == REPO
        and pub["workflow"] == "pypi-release.yml"
        and pub.get("environment") in (None, "pypi"),
        "wheel publisher",
    )
    # Pin only the signed attestation (including certificate and log proof), verified
    # independently with pypi-attestations, not the index's unsigned wrapper.
    need(
        len(bundle["attestations"]) == 1 and digest(bundle["attestations"][0]) == PROVENANCE_SHA,
        "wheel attestation changed",
    )
    st = json.loads(
        base64.b64decode(bundle["attestations"][0]["envelope"]["statement"], validate=True),
        object_pairs_hook=pairs,
    )
    need(
        st["predicateType"] == "https://docs.pypi.org/attestations/publish/v1"
        and st["subject"] == [{"name": WHEEL, "digest": {"sha256": WHEEL_SHA}}],
        "wheel subject",
    )


def stage(dest, asset, m):
    expected = Path(os.environ["GITHUB_WORKSPACE"]).resolve() / "release-assets"
    need(
        dest == expected and dest.resolve() == expected and not dest.exists() and not dest.is_symlink(),
        "stage destination",
    )
    validate_asset(asset)
    dest.mkdir(mode=0o700)
    directory = dest / "sdist"
    directory.mkdir(mode=0o700)
    with (directory / SDIST).open("xb") as f:
        f.write(asset)
    original.check_file(m, dest, "sdist")
    need(list(dest.iterdir()) == [directory], "unexpected staging directory")


def gate(manifest, dest=None):
    sha = check_context()
    run_id = os.environ["GITHUB_RUN_ID"]
    need(re.fullmatch("[1-9][0-9]{0,18}", run_id) and int(run_id) != INCIDENT_RUN, "recovery run")
    m = original.load(manifest)
    need(
        hashlib.sha256(manifest.read_bytes()).hexdigest() == MANIFEST_SHA
        and m["version"] == "3.1.3"
        and m["commit"] == SOURCE
        and m["release_id"] == RELEASE
        and m["assets"][SDIST]["id"] == ASSET_ID,
        "original manifest",
    )
    workflow_run(int(run_id), sha, PROMOTER, original.WORKFLOW, 467989917, "push")
    recovery_commit(sha)
    incident()
    qualify(m)
    asset = source_bytes(m)
    wheel_only(m)
    protected_master(sha)
    if dest is not None:
        stage(dest, asset, m)


def main(argv):
    need((len(argv) == 3 and argv[1] == "verify") or (len(argv) == 4 and argv[1] == "stage"), "usage")
    gate(Path(argv[2]), Path(argv[3]) if len(argv) == 4 else None)
    print(
        "Verified incident, release and wheel-only state; "
        + ("source staged" if len(argv) == 4 else "no staging")
    )


if __name__ == "__main__":
    try:
        main(sys.argv)
    except Refusal as exc:
        sys.exit("recovery refused: " + str(exc))
    except Exception as exc:
        sys.exit("recovery refused: " + type(exc).__name__)
