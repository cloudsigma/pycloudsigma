#!/usr/bin/env python3
"""Fail-closed verifier for the separately reviewed final SDK release."""

import email.parser
import hashlib
import time
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
import urllib.parse
import zipfile
import io
import tarfile

REPO = "cloudsigma/pycloudsigma"
API = "https://api.github.com/repos/" + REPO
REPO_ID = 10505964
ORG_ID = 2410618
ACTOR_ID = 8023624
MAX = 32 * 1024 * 1024
QUALIFIERS = {
    "offline": (".github/workflows/offline.yml", 382997158, "workflow_dispatch"),
    "package": (".github/workflows/dev-closure.yml", 387410421, "workflow_dispatch"),
    "live_qa": (".github/workflows/live-qa.yml", 398474494, "push"),
}
WORKFLOW = ".github/workflows/pypi-release.yml"
MANIFEST = "releases/pypi/final.json"
ACTOR = "rjcloudsigma"
PYTHONS = ("3.10", "3.11", "3.12", "3.13", "3.14")
JOB_STEPS = {
    "offline": {f"offline ({v})": {"Build and install exact SDK", "Offline finite suite",
                                     "Offline extended suite", "Final release verifier offline controls"}
                for v in PYTHONS},
    "package": {"check-export": {"Test and verify offline Poetry export"},
                **{f"dev-closure ({v})": {"Guarded finite development-consumer checks"}
                   for v in PYTHONS}},
    "live_qa": {"Read-only next QA smoke": {"Run authenticated read-only smoke checks", "Probe required read routes"},
                "Owned-resource CRUD lifecycle": {"Run owned tag and disposable-drive lifecycles"}},
}



class Refusal(ValueError):
    pass


def need(v, why):
    if not v:
        raise Refusal(why)


def pairs(items):
    d = {}
    for k, v in items:
        need(k not in d, "duplicate JSON key")
        d[k] = v
    return d


def validate(m):
    need(
        set(m)
        == {
            "schema",
            "project",
            "version",
            "tag",
            "release_id",
            "repository",
            "repository_id",
            "owner_id",
            "commit",
            "assets",
            "qualification",
            "promoter",
        },
        "manifest schema",
    )
    need(
        type(m["schema"]) is int and m["schema"] == 2
        and m["project"] == "cloudsigma"
        and m["repository"] == REPO
        and m["repository_id"] == REPO_ID
        and m["owner_id"] == ORG_ID,
        "identity",
    )
    promoter = m["promoter"]
    need(type(promoter) is dict and set(promoter) == {"login", "id"}
         and type(promoter["login"]) is str
         and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", promoter["login"])
         and not re.search(r"--", promoter["login"])
         and type(promoter["id"]) is int and promoter["id"] > 0 and promoter["id"] != ACTOR_ID
         and promoter["login"].lower() != ACTOR,
         "separate human promoter")
    need(
        re.fullmatch(r"3\.[1-9][0-9]*\.(?:0|[1-9][0-9]*)", m["version"])
        and m["version"] not in {"3.0.0"},
        "future final version",
    )
    need(
        m["tag"] == "v" + m["version"]
        and type(m["release_id"]) is int and m["release_id"] > 0,
        "release pin",
    )
    need(re.fullmatch("[0-9a-f]{40}", m["commit"]), "commit pin")
    names = {
        "cloudsigma-" + m["version"] + "-py3-none-any.whl",
        "cloudsigma-" + m["version"] + ".tar.gz",
    }
    need(set(m["assets"]) == names, "wheel and sdist only")
    for n, a in m["assets"].items():
        need(
            set(a) == {"id", "size", "sha256"}
            and type(a["id"]) is int
            and a["id"] > 0
            and type(a["size"]) is int
            and 0 < a["size"] <= MAX
            and re.fullmatch("[0-9a-f]{64}", a["sha256"]),
            "asset pin",
        )
    need(
        set(m["qualification"]) == {"offline", "package", "live_qa"},
        "qualified provenance required",
    )
    need(len({x["id"] for x in m["assets"].values()}) == 2, "duplicate asset ID")
    need(len({x["run_id"] for x in m["qualification"].values()}) == 3, "duplicate qualification")
    for k, v in m["qualification"].items():
        need(
            set(v) == {"run_id", "workflow", "sha"}
            and type(v["run_id"]) is int
            and v["run_id"] > 0
            and v["sha"] == m["commit"] and v["workflow"] == QUALIFIERS[k][0],
            "qualification pin",
        )
    return m


def load(path):
    path = Path(path)
    st = path.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= 65536, "manifest file")
    return load_bytes(path.read_bytes())


def load_bytes(data):
    return validate(json.loads(data, object_pairs_hook=pairs))


def context(
    attempt, event, branch, workflow, sha, master, workflow_sha, protected, actor,
    promoter_id,
):
    expected_id = ACTOR_ID if event == "workflow_dispatch" else promoter_id
    need(
        attempt == 1
        and event in {"push", "workflow_dispatch"}
        and branch == "master"
        and workflow == ".github/workflows/pypi-release.yml"
        and sha == master
        and workflow_sha == master
        and protected is True
        and actor == expected_id,
        "run context",
    )


def get(url, limit=MAX, accept="application/json", asset=False, status=200):
    p = urllib.parse.urlsplit(url)
    need(
        p.scheme == "https"
        and p.netloc
        in {
            "api.github.com",
            "pypi.org",
            "files.pythonhosted.org",
            "release-assets.githubusercontent.com",
        }
        and not p.fragment,
        "URL origin",
    )
    c = http.client.HTTPSConnection(p.netloc, timeout=20)
    try:
        c.request(
            "GET",
            p.path + (("?" + p.query) if p.query else ""),
            headers={
                "User-Agent": "cloudsigma-final-release-verifier",
                "Accept": accept,
            },
        )
        r = c.getresponse()
        if asset and r.status == 302:
            location = r.getheader("Location", "")
            target = urllib.parse.urlsplit(location)
            need(
                target.scheme == "https"
                and target.netloc == "release-assets.githubusercontent.com"
                and not target.fragment,
                "asset redirect origin",
            )
            c.close()
            return get(location, limit, accept, asset=False)
        need(r.status == status and not r.getheader("Location"), "HTTP " + str(r.status))
        b = r.read(limit + 1)
        need(
            0 < len(b) <= limit
            and r.getheader("Content-Encoding") in (None, "identity"),
            "response size/encoding",
        )
        need(r.getheader("Content-Length") in (None, str(len(b))), "response length")
        return b
    finally:
        c.close()


def obj(url):
    return json.loads(get(url), object_pairs_hook=pairs)


def verify(
    m,
    master,
    actor,
    attempt,
    event,
    branch,
    workflow,
    sha,
    workflow_sha=None,
    protected=False,
):
    validate(m)
    promoter_id = m["promoter"]["id"]
    need(workflow in (WORKFLOW, REPO + "/" + WORKFLOW + "@refs/heads/master"), "workflow ref")
    workflow = WORKFLOW
    context(
        attempt,
        event,
        branch,
        workflow,
        sha,
        master,
        workflow_sha or "",
        protected,
        actor,
        promoter_id,
    )
    rehearsal = event == "workflow_dispatch" and os.environ.get("VERIFY_ONLY") == "true"
    need(event == "push" or rehearsal, "event")
    repo = obj(API)
    need(
        repo["id"] == REPO_ID
        and repo["full_name"] == REPO
        and repo["owner"]["id"] == ORG_ID
        and repo["default_branch"] == "master"
        and not repo["fork"],
        "repository",
    )
    run = obj(API + "/actions/runs/" + os.environ.get("GITHUB_RUN_ID", "0"))
    need(
        str(run["id"]) == os.environ["GITHUB_RUN_ID"] and run["run_attempt"] == 1
        and run["path"] == workflow
        and run["event"] == event
        and run["head_branch"] == "master"
        and run["head_sha"] == master
        and run["actor"]["id"] == (ACTOR_ID if event == "workflow_dispatch" else m["promoter"]["id"])
        and run["actor"]["login"] == (ACTOR if event == "workflow_dispatch" else m["promoter"]["login"])
        and run["actor"]["type"] == "User"
        and run["triggering_actor"]["id"] == run["actor"]["id"]
        and run["triggering_actor"]["login"] == run["actor"]["login"]
        and run["triggering_actor"]["type"] == "User",
        "official run",
    )
    br = obj(API + "/branches/master")
    need(br["protected"] is True and br["commit"]["sha"] == master, "protected master")
    tag = obj(API + "/git/ref/tags/" + m["tag"])
    need(
        tag["ref"] == "refs/tags/" + m["tag"] and tag["object"]["type"] == "tag",
        "annotated tag",
    )
    signed_tag = obj(API + "/git/tags/" + tag["object"]["sha"])
    need(
        signed_tag["verification"]["verified"] is True
        and signed_tag["object"]["type"] == "commit"
        and signed_tag["object"]["sha"] == m["commit"],
        "signed tag target",
    )
    commit = obj(API + "/commits/" + m["commit"])
    need(
        commit["sha"] == m["commit"]
        and commit["commit"]["verification"]["verified"] is True,
        "signed source",
    )
    manifest_commit = obj(API + "/commits/" + master)
    need(
        manifest_commit["sha"] == master
        and manifest_commit["commit"]["verification"]["verified"] is True,
        "unsigned manifest commit",
    )
    comparison = obj(API + "/compare/" + m["commit"] + "..." + master)
    need(
        comparison["status"] == "ahead" and master != m["commit"]
        and comparison["base_commit"]["sha"] == m["commit"],
        "release source not ancestor of manifest commit",
    )
    files = manifest_commit.get("files", [])
    need(
        len(files) == 1 and files[0].get("filename") == "releases/pypi/final.json",
        "manifest-only release commit",
    )
    for k, pin in m["qualification"].items():
        q = obj(API + "/actions/runs/" + str(pin["run_id"]))
        need(
            q["id"] == pin["run_id"]
            and q["path"] == pin["workflow"]
            and q["head_sha"] == pin["sha"]
            and q["status"] == "completed"
            and q["conclusion"] == "success"
            and q["run_attempt"] == 1
            and q["head_branch"] == "master"
            and q["repository"]["id"] == REPO_ID
            and q["head_repository"]["id"] == REPO_ID
            and q["head_sha"] == m["commit"],
            "qualification run",
        )
    for path in ("/releases/" + str(m["release_id"]), "/releases/tags/" + m["tag"]):
        rel = obj(API + path)
        need(
            rel["id"] == m["release_id"]
            and rel["tag_name"] == m["tag"]
            and rel["target_commitish"] == m["commit"]
            and not rel["draft"]
            and not rel["prerelease"]
            and rel["author"]["id"] == ACTOR_ID
            and rel["published_at"],
            "release provenance",
        )
        need(
            len(rel["assets"]) == 2 and {a["name"] for a in rel["assets"]} == set(m["assets"]), "release inventory"
        )
        for a in rel["assets"]:
            x = m["assets"][a["name"]]
            need(
                a["id"] == x["id"]
                and a["size"] == x["size"]
                and a["state"] == "uploaded"
                and a.get("digest") == "sha256:" + x["sha256"]
                and a["uploader"]["id"] == ACTOR_ID,
                "release asset",
            )
    downloaded = {}
    for name, pin in m["assets"].items():
        data = get(
            API + "/releases/assets/" + str(pin["id"]),
            pin["size"],
            "application/octet-stream",
            asset=True,
        )
        need(
            len(data) == pin["size"]
            and hashlib.sha256(data).hexdigest() == pin["sha256"],
            "asset bytes",
        )
        downloaded[name] = data
        if name.endswith(".whl"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                mn = m["project"] + "-" + m["version"] + ".dist-info/METADATA"
                need(z.namelist().count(mn) == 1 and z.getinfo(mn).file_size <= 32768, "wheel metadata")
                metadata(z.read(mn), m["version"])
        else:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                root = "cloudsigma-" + m["version"]
                seen = set()
                for member in archive:
                    parts = member.name.split("/")
                    need(len(seen) < 250 and parts[0] == root and member.name not in seen
                         and all(part not in ("", ".", "..") and "\\" not in part for part in parts)
                         and (member.isdir() or (member.isfile() and not member.issparse())), "archive member")
                    seen.add(member.name)
                    if member.name == root + "/PKG-INFO":
                        need(member.isfile() and member.size <= 32768, "sdist metadata")
                        metadata(archive.extractfile(member).read(32769), m["version"])
                need(root + "/PKG-INFO" in seen, "missing PKG-INFO")
    vacancy(m, state="absent")
    return downloaded


def metadata(data, version):
    headers = email.parser.BytesHeaderParser().parsebytes(data)
    need(not headers.defects and headers.get_all("Name") == ["cloudsigma"]
         and headers.get_all("Version") == [version], "distribution metadata")


def vacancy(m, state="absent"):
    names = sorted(m["assets"])
    p = obj("https://pypi.org/pypi/cloudsigma/json")
    s = json.loads(
        get(
            "https://pypi.org/simple/cloudsigma/",
            accept="application/vnd.pypi.simple.v1+json",
        ),
        object_pairs_hook=pairs,
    )
    wheel_name = next(n for n in names if n.endswith(".whl"))
    expected = {"absent": set(), "wheel": {wheel_name}, "complete": set(names)}[state]
    need(p["info"]["name"] == s["name"] == "cloudsigma", "project name")
    rows = p["releases"].get(m["version"], [])
    existing = {f["filename"] for f in rows}
    need(len(existing) == len(rows), "duplicate file")
    need(len(s["files"]) == len({f["filename"] for f in s["files"]}), "duplicate index entry")
    simple_existing = set(names) & {x["filename"] for x in s["files"]}
    need(existing == expected and simple_existing == expected, "PyPI state mismatch")
    if state == "absent":
        need(
            m["version"] not in p["releases"] and m["version"] not in s["versions"],
            "PyPI vacancy mismatch",
        )
        return
    need(
        s["name"] == "cloudsigma" and m["version"] in s["versions"],
        "PyPI readback version",
    )
    files = p["releases"][m["version"]]
    need({x["filename"] for x in files} == expected, "PyPI readback inventory")
    simple = {x["filename"]: x for x in s["files"] if x["filename"] in names}
    need(set(simple) == expected, "PyPI Simple readback")
    for f in files:
        name = f["filename"]
        pin = m["assets"][name]
        need(
            f.get("digests", {}).get("sha256") == pin["sha256"]
            and f["size"] == pin["size"]
            and not f.get("yanked", False),
            "PyPI file metadata",
        )
        need(simple[name].get("url") == f["url"], "PyPI Simple URL mismatch")
        location = urllib.parse.urlsplit(f["url"])
        need(location.scheme == "https" and location.netloc == "files.pythonhosted.org"
             and location.path.endswith("/" + name) and not location.query and not location.fragment,
             "unexpected file origin")
        data = get(f["url"], pin["size"], "application/octet-stream")
        need(
            len(data) == pin["size"]
            and hashlib.sha256(data).hexdigest() == pin["sha256"],
            "PyPI readback bytes",
        )


def stage(m, source, dest):
    need(
        source.is_dir() and {x.name for x in source.iterdir()} == set(m["assets"]),
        "source inventory",
    )
    need(not dest.exists() and not dest.is_symlink(), "staging exists")
    dest.mkdir(mode=0o700)
    for name, p in m["assets"].items():
        src = source / name
        st = src.lstat()
        need(
            stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size == p["size"],
            "staged file type/size",
        )
        b = src.read_bytes()
        need(hashlib.sha256(b).hexdigest() == p["sha256"], "staged hash")
        dst = dest / name
        with dst.open("xb") as f:
            f.write(b)
    need({x.name for x in dest.iterdir()} == set(m["assets"]), "staging inventory")


def official_evidence(m, master, event):
    promoter_login = m["promoter"]["login"]
    promoter_id = m["promoter"]["id"]
    ref = obj(API + "/commits/" + master)
    need(len(ref["parents"]) == 1 and ref["parents"][0]["sha"] == m["commit"], "release is not immediate parent")
    need(len(ref["files"]) == 1 and ref["files"][0]["filename"] == MANIFEST
         and ref["files"][0]["status"] in ("added", "modified"), "manifest change")
    if event == "push":
        payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes(), object_pairs_hook=pairs)
        need(payload["ref"] == "refs/heads/master" and payload["after"] == master
             and payload["before"] == m["commit"] and payload["forced"] is False
             and payload["deleted"] is False and payload["created"] is False, "unexpected push")
    prs = obj(API + "/commits/" + master + "/pulls?per_page=100")
    need(len(prs) == 1, "ambiguous promotion PR")
    pr = prs[0]
    need(pr["merged_at"] and pr["merge_commit_sha"] == master and pr["state"] == "closed"
         and pr["base"]["ref"] == "master" and pr["base"]["sha"] == m["commit"]
         and pr["base"]["repo"]["id"] == pr["head"]["repo"]["id"] == REPO_ID
         and pr["user"]["id"] == ACTOR_ID and pr["user"]["login"] == ACTOR
         and pr["user"]["type"] == "User", "promotion PR")
    number = pr["number"]
    need(type(number) is int and number > 0, "promotion PR number")
    exact_pr = obj(API + "/pulls/" + str(number))
    need(exact_pr["number"] == number and exact_pr["merged_at"] == pr["merged_at"]
         and exact_pr["merge_commit_sha"] == master and exact_pr["state"] == "closed"
         and exact_pr["base"]["ref"] == "master" and exact_pr["base"]["sha"] == m["commit"]
         and exact_pr["base"]["repo"]["id"] == exact_pr["head"]["repo"]["id"] == REPO_ID
         and exact_pr["user"]["id"] == ACTOR_ID and exact_pr["user"]["login"] == ACTOR
         and exact_pr["user"]["type"] == "User"
         and exact_pr["head"]["sha"] == pr["head"]["sha"]
         and exact_pr["head"]["ref"] == pr["head"]["ref"]
         and (event != "push" or (
             exact_pr["merged_by"]["login"] == promoter_login
             and exact_pr["merged_by"]["id"] == promoter_id
             and exact_pr["merged_by"]["type"] == "User")),
         "manifest-only PR and separate merger")
    for kind, pin in m["qualification"].items():
        url = API + "/actions/runs/" + str(pin["run_id"])
        run = obj(url)
        path, wid, trigger = QUALIFIERS[kind]
        need(run["workflow_id"] == wid and run["path"] == path and run["event"] == trigger
             and run["actor"]["id"] == run["triggering_actor"]["id"] == ACTOR_ID
             and run["actor"]["login"] == run["triggering_actor"]["login"] == ACTOR
             and run["actor"]["type"] == run["triggering_actor"]["type"] == "User"
             and run["head_sha"] == m["commit"] and run["run_attempt"] == 1,
             "wrong qualification authority")
        page = obj(url + "/attempts/1/jobs?per_page=100")
        jobs = page["jobs"]
        names = JOB_STEPS[kind]
        need(page["total_count"] == len(jobs) == len(names) and {j["name"] for j in jobs} == set(names),
             "qualification matrix incomplete")
        for job in jobs:
            need(job["run_id"] == run["id"] and job["head_sha"] == m["commit"]
                 and job["status"] == "completed" and job["conclusion"] == "success"
                 and names[job["name"]] <= {step["name"] for step in job["steps"]}
                 and all(step["conclusion"] == "success" for step in job["steps"]), "job not green")


def public_state(m, state):
    vacancy(m, state)
    url = "https://pypi.org/pypi/cloudsigma/" + m["version"] + "/json"
    if state == "absent":
        need(json.loads(get(url, status=404), object_pairs_hook=pairs) == {"message": "Not Found"},
             "version exists or ambiguous")
        return
    doc = obj(url)
    expected = {name for name in m["assets"] if state == "complete" or name.endswith(".whl")}
    need(doc["info"]["name"] == "cloudsigma" and doc["info"]["version"] == m["version"]
         and len(doc["urls"]) == len(expected) and {f["filename"] for f in doc["urls"]} == expected,
         "version inventory")
    index = json.loads(get("https://pypi.org/simple/cloudsigma/", accept="application/vnd.pypi.simple.v1+json"),
                       object_pairs_hook=pairs)
    for row in doc["urls"]:
        name = row["filename"]
        matches = [item for item in index["files"] if item["filename"] == name]
        need(len(matches) == 1, "ambiguous Simple entry")
        item = matches[0]
        pin = m["assets"][name]
        need(item["hashes"]["sha256"] == row["digests"]["sha256"] == pin["sha256"]
             and item["size"] == row["size"] == pin["size"] and row["yanked"] is item["yanked"] is False
             and row["url"] == item["url"], "version metadata inconsistent")


def run_verify(m):
    env = os.environ
    master = env["GITHUB_SHA"]
    event = env["GITHUB_EVENT_NAME"]
    promoter = m["promoter"]
    configured_login = env.get("PYPI_PROMOTER_LOGIN", "")
    configured_id = env.get("PYPI_PROMOTER_ID", "")
    if event == "push":
        need(type(configured_login) is str
             and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", configured_login)
             and re.fullmatch(r"[1-9][0-9]*", configured_id)
             and int(configured_id) == promoter["id"]
             and configured_login == promoter["login"]
             and configured_login.lower() != ACTOR,
             "promoter configuration")
    else:
        configured_login, configured_id = ACTOR, str(ACTOR_ID)
    need(env["GITHUB_REPOSITORY"] == REPO and env["GITHUB_REPOSITORY_ID"] == str(REPO_ID)
         and env["GITHUB_REPOSITORY_OWNER_ID"] == str(ORG_ID)
         and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] ==
             (ACTOR if event == "workflow_dispatch" else configured_login)
         and env["GITHUB_ACTOR_ID"] == configured_id
         and env["GITHUB_RUN_ATTEMPT"] == "1"
         and env["GITHUB_REF"] == "refs/heads/master" and env["GITHUB_REF_PROTECTED"] == "true"
         and env["GITHUB_WORKFLOW_REF"] == REPO + "/" + WORKFLOW + "@refs/heads/master"
         and env["GITHUB_WORKFLOW_SHA"] == master and re.fullmatch("[a-f0-9]{40}", master), "runner identity")
    data = verify(
        m,
        master,
        int(env["GITHUB_ACTOR_ID"]),
        int(env["GITHUB_RUN_ATTEMPT"]),
        event,
        env["GITHUB_REF_NAME"],
        env["GITHUB_WORKFLOW_REF"],
        master,
        workflow_sha=env["GITHUB_WORKFLOW_SHA"],
        protected=env["GITHUB_REF_PROTECTED"] == "true",
    )
    official_evidence(m, master, event)
    public_state(m, "absent")
    return data


def split(m, data, root):
    need(set(data) == set(m["assets"]), "asset pair")
    root.mkdir(mode=0o700)
    for name, data_bytes in data.items():
        directory = root / ("wheel" if name.endswith(".whl") else "sdist")
        directory.mkdir(mode=0o700)
        with (directory / name).open("xb") as output:
            output.write(data_bytes)
    for kind in ("wheel", "sdist"):
        check_file(m, root, kind)


def check_file(m, root, kind):
    folder = root / kind
    need(not root.is_symlink() and not folder.is_symlink() and folder.is_dir(), "unsafe folder")
    name, = [n for n in m["assets"] if n.endswith(".whl") == (kind == "wheel")]
    need([f.name for f in folder.iterdir()] == [name], "unexpected staged files")
    file = folder / name
    info = file.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == m["assets"][name]["size"]
         and hashlib.sha256(file.read_bytes()).hexdigest() == m["assets"][name]["sha256"], "staged hash")


def main():
    cmd = sys.argv[1]
    m = load(sys.argv[2])
    if cmd == "verify":
        run_verify(m)
    elif cmd == "split":
        need(os.environ["GITHUB_EVENT_NAME"] == "push", "no manual promotion")
        split(m, run_verify(m), Path(sys.argv[3]))
    elif cmd == "wheel" or cmd == "complete":
        # Read-only propagation checks. Never resubmit or alter a mismatched upload.
        for delay in (0, 5, 10, 15):
            time.sleep(delay)
            try:
                public_state(m, cmd)
                break
            except Refusal:
                if delay == 15:
                    raise
        if cmd == "wheel":
            check_file(m, Path(sys.argv[3]), "sdist")
    else:
        raise Refusal("command")
    print("verification passed")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(
            "refused:",
            e if isinstance(e, Refusal) else type(e).__name__,
            file=sys.stderr,
        )
        raise SystemExit(1)
