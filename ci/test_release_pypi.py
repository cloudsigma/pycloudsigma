import hashlib
import io
import json
import os
import socket
import tempfile
import unittest
import zipfile
import tarfile
from pathlib import Path
from unittest.mock import patch
import importlib.util
import re

_spec = importlib.util.spec_from_file_location(
    "release_pypi", Path(__file__).with_name("release_pypi.py")
)
r = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(r)


class NoSocket:
    def __init__(self, *a, **k):
        raise AssertionError("network forbidden")


def fixture():
    ver = "3.4.2"
    wheel = "cloudsigma-" + ver + "-py3-none-any.whl"
    sdist = "cloudsigma-" + ver + ".tar.gz"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(
            "cloudsigma-" + ver + ".dist-info/METADATA",
            "Metadata-Version: 2.1\nName: cloudsigma\nVersion: " + ver + "\n",
        )
    tarout = io.BytesIO()
    metadata = (
        "Metadata-Version: 2.1\nName: cloudsigma\nVersion: " + ver + "\n"
    ).encode()
    with tarfile.open(fileobj=tarout, mode="w:gz") as archive:
        info = tarfile.TarInfo("cloudsigma-" + ver + "/PKG-INFO")
        info.size = len(metadata)
        archive.addfile(info, io.BytesIO(metadata))
    blobs = {wheel: out.getvalue(), sdist: tarout.getvalue()}
    m = {
        "schema": 2,
        "promoter": {"login": "synthetic-promoter", "id": 900001},
        "project": "cloudsigma",
        "version": ver,
        "tag": "v" + ver,
        "release_id": 773311,
        "repository": r.REPO,
        "repository_id": r.REPO_ID,
        "owner_id": r.ORG_ID,
        "commit": "a" * 40,
        "assets": {},
        "qualification": {},
    }
    for i, (n, b) in enumerate(blobs.items(), 1):
        m["assets"][n] = {
            "id": 99100 + i,
            "size": len(b),
            "sha256": hashlib.sha256(b).hexdigest(),
        }
    for i, k in enumerate(("offline", "package", "live_qa"), 1):
        m["qualification"][k] = {
            "run_id": 78000 + i,
            "workflow": {
                "offline": ".github/workflows/offline.yml",
                "package": ".github/workflows/dev-closure.yml",
                "live_qa": ".github/workflows/live-qa.yml",
            }[k],
            "sha": "a" * 40,
        }
    return m, blobs


class Tests(unittest.TestCase):
    def setUp(self):
        self.m, self.blobs = fixture()
        guard = patch.object(socket, "socket", NoSocket)
        guard.start()
        self.addCleanup(guard.stop)

    def test_required_qualification_steps_match_workflow_source(self):
        # Independent literal expectations: verifier constants are not evidence.
        required = {
            ".github/workflows/offline.yml": {"offline": {
                "Build and install exact SDK", "Offline finite suite",
                "Offline extended suite", "Final release verifier offline controls",
            }},
            ".github/workflows/dev-closure.yml": {
                "check-export": {"Test and verify offline Poetry export"},
                "dev-closure": {"Guarded finite development-consumer checks"},
            },
            ".github/workflows/live-qa.yml": {
                "read-only-smoke": {
                    "Run authenticated read-only smoke checks", "Probe required read routes",
                },
                "owned-resource-lifecycle": {"Run owned tag and disposable-drive lifecycles"},
            },
        }
        # Compare both sides with the independent expectations. A change to
        # JOB_STEPS must not silently change the simulated evidence as well.
        groups = {
            "offline": ("offline", "offline"),
            "check-export": ("package", "check-export"),
            "dev-closure": ("package", "dev-closure"),
            "read-only-smoke": ("live_qa", "Read-only next QA smoke"),
            "owned-resource-lifecycle": ("live_qa", "Owned-resource CRUD lifecycle"),
        }
        root = Path(__file__).resolve().parents[1]
        for workflow, jobs in required.items():
            lines = (root / workflow).read_text().splitlines()
            for job, labels in jobs.items():
                kind, display = groups[job]
                self.assertEqual(r.QUALIFIERS[kind][0], workflow)
                matrix = job in ("offline", "dev-closure")
                display_names = [f"{display} ({v})" for v in r.PYTHONS] if matrix else [display]
                for name in display_names:
                    self.assertEqual(r.JOB_STEPS[kind][name], labels, name)
                start = next((i for i, line in enumerate(lines)
                              if re.fullmatch(r"  " + re.escape(job) + r":", line)), None)
                self.assertIsNotNone(start, f"missing job {job} in {workflow}")
                end = next((i for i in range(start + 1, len(lines))
                            if re.match(r"^  [A-Za-z0-9_-]+:", lines[i])), len(lines))
                names = {m.group(1) for line in lines[start:end]
                         if (m := re.match(r"^      - name: (.+)$", line))}
                self.assertTrue(labels <= names,
                                f"{workflow} job {job} missing named steps: {sorted(labels - names)}")

    def test_future_stable_positive_full_verification(self):
        m = self.m
        calls = []

        def obj(u):
            calls.append(u)
            if u == r.API:
                return {
                    "id": r.REPO_ID,
                    "full_name": r.REPO,
                    "owner": {"id": r.ORG_ID},
                    "default_branch": "master",
                    "fork": False,
                }
            if u.endswith("/branches/master"):
                return {"protected": True, "commit": {"sha": "c" * 40}}
            if "/git/ref/tags/" in u:
                return {
                    "ref": "refs/tags/" + m["tag"],
                    "object": {"type": "tag", "sha": "d" * 40},
                }
            if "/git/tags/" in u:
                return {
                    "verification": {"verified": True},
                    "object": {"type": "commit", "sha": m["commit"]},
                }
            if "/compare/" in u:
                return {"status": "ahead", "base_commit": {"sha": m["commit"]}}
            if "/commits/" + m["commit"] in u:
                return {
                    "sha": m["commit"],
                    "commit": {"verification": {"verified": True}},
                    "files": [],
                }
            if "/commits/" + "c" * 40 in u:
                return {
                    "sha": "c" * 40,
                    "commit": {"verification": {"verified": True}},
                    "files": [{"filename": "releases/pypi/final.json"}],
                }
            if "/actions/runs/" in u:
                if "773311" in u:
                    return {
                        "id": 773311,
                        "path": ".github/workflows/pypi-release.yml",
                        "run_attempt": 1,
                        "event": "push",
                        "head_branch": "master",
                        "head_sha": "c" * 40,
                        "actor": {"id": 900001, "login": "synthetic-promoter", "type": "User"},
                        "triggering_actor": {"id": 900001, "login": "synthetic-promoter", "type": "User"},
                    }
                pin = next(
                    x for x in m["qualification"].values() if str(x["run_id"]) in u
                )
                return {
                    "id": pin["run_id"],
                    "path": pin["workflow"],
                    "head_sha": pin["sha"],
                    "status": "completed",
                    "conclusion": "success",
                    "run_attempt": 1,
                    "head_branch": "master",
                    "repository": {"id": r.REPO_ID},
                    "head_repository": {"id": r.REPO_ID},
                }
            if "/releases/" in u:
                return {
                    "id": m["release_id"],
                    "tag_name": m["tag"],
                    "target_commitish": m["commit"],
                    "draft": False,
                    "prerelease": False,
                    "published_at": "synthetic",
                    "author": {"id": r.ACTOR_ID},
                    "assets": [
                        {
                            "name": n,
                            "id": p["id"],
                            "size": p["size"],
                            "state": "uploaded",
                            "digest": "sha256:" + p["sha256"],
                            "uploader": {"id": r.ACTOR_ID},
                        }
                        for n, p in m["assets"].items()
                    ],
                }
            if "pypi.org/pypi/cloudsigma/json" in u:
                return {
                    "info": {"name": "cloudsigma"},
                    "releases": {"2.0.0": ["historical"]},
                }
            if "/simple/cloudsigma/" in u:
                return {"name": "cloudsigma", "versions": ["2.0.0"], "files": []}
            raise AssertionError(u)

        with (
            patch.object(r, "obj", obj),
            patch.object(
                r,
                "get",
                lambda u, *a, **k: (
                    json.dumps(
                        {"name": "cloudsigma", "versions": ["2.0.0"], "files": []}
                    ).encode()
                    if "/simple/cloudsigma/" in u
                    else next(
                        b
                        for n, b in self.blobs.items()
                        if "/assets/" + str(m["assets"][n]["id"]) in u
                    )
                ),
            ),
            patch.dict(os.environ, {"GITHUB_RUN_ID": "773311"}),
        ):
            r.verify(
                m,
                "c" * 40,
                900001,
                1,
                "push",
                "master",
                ".github/workflows/pypi-release.yml",
                "c" * 40,
                workflow_sha="c" * 40,
                protected=True,
            )
        self.assertTrue(calls)

    def test_stage_exact_pair_and_refuse_preexisting(self):
        with tempfile.TemporaryDirectory() as t:
            src = Path(t) / "source"
            dst = Path(t) / "stage"
            src.mkdir()
            for n, b in self.blobs.items():
                (src / n).write_bytes(b)
            r.stage(self.m, src, dst)
            self.assertEqual(set(x.name for x in dst.iterdir()), set(self.blobs))
            with self.assertRaises(r.Refusal):
                r.stage(self.m, src, dst)

    def test_reject_versions_tags_aliases(self):
        for v in ["3.0.0", "2.9.9", "3.4.2rc1", "3.4.2.post1", "3.4.2+alias", "v3.4.2"]:
            m = dict(self.m)
            m["version"] = v
            m["tag"] = "v" + v
            with self.subTest(v=v), self.assertRaises(r.Refusal):
                r.load_bytes(json.dumps(m))

    def test_reject_manifest_shape_and_conflicts(self):
        for mutate in (
            lambda m: m.update(version="3.0.0"),
            lambda m: m.update(tag="v3.4.3"),
            lambda m: m.update(assets={}),
            lambda m: m.update(repository_id=1),
            lambda m: m.update(qualification={}),
        ):
            m = dict(self.m)
            mutate(m)
            with self.subTest(m=m), self.assertRaises(r.Refusal):
                r.validate(m)
        for promoter in ({"login": "rjcloudsigma", "id": 8023624},
                         {"login": "bad--login", "id": 900001},
                         {"login": "synthetic-promoter", "id": True}):
            m = dict(self.m, promoter=promoter)
            with self.subTest(promoter=promoter), self.assertRaises(r.Refusal):
                r.validate(m)
        with self.assertRaises(r.Refusal):
            r.validate(dict(self.m, schema=1))

    def test_reject_run_attempt_fork_and_actor(self):
        args = (
            "master",
            ".github/workflows/pypi-release.yml",
            "c" * 40,
            "c" * 40,
            "c" * 40,
            True,
        )
        for attempt, event, actor in (
            (2, "push", r.ACTOR_ID),
            (1, "pull_request", r.ACTOR_ID),
            (1, "push", 99),
        ):
            with (
                self.subTest(attempt=attempt, event=event, actor=actor),
                self.assertRaises(r.Refusal),
            ):
                r.context(attempt, event, *args, actor, 900001)
        with self.assertRaises(r.Refusal):
            r.context(
                1,
                "push",
                "master",
                ".github/workflows/other.yml",
                "c" * 40,
                "c" * 40,
                "c" * 40,
                True,
                900001,
                900001,
            )
        with self.assertRaises(r.Refusal):
            r.context(
                1,
                "push",
                "master",
                ".github/workflows/pypi-release.yml",
                "c" * 40,
                "c" * 40,
                "d" * 40,
                True,
                900001,
                900001,
            )
        with self.assertRaises(r.Refusal):
            r.context(
                1,
                "push",
                "master",
                ".github/workflows/pypi-release.yml",
                "c" * 40,
                "c" * 40,
                "c" * 40,
                False,
                900001,
                900001,
            )

    def test_reject_stage_mutation_and_extra(self):
        with tempfile.TemporaryDirectory() as t:
            src = Path(t) / "source"
            src.mkdir()
            for n, b in self.blobs.items():
                (src / n).write_bytes(b)
            (src / "extra").write_bytes(b"x")
            with self.assertRaises(r.Refusal):
                r.stage(self.m, src, Path(t) / "out")

    def test_socket_is_denied(self):
        with patch.object(socket, "socket", NoSocket):
            with self.assertRaises(AssertionError):
                socket.socket()

    def test_asset_redirect_allowlist(self):
        class Response:
            def __init__(self, status, location=None):
                self.status = status
                self.location = location

            def getheader(self, name, default=None):
                return self.location if name == "Location" else default

            def read(self, n):
                return b"bytes"

        class Conn:
            replies = []

            def __init__(self, *a, **k):
                pass

            def request(self, *a, **k):
                pass

            def getresponse(self):
                return self.replies.pop(0)

            def close(self):
                pass

        Conn.replies = [
            Response(302, "https://release-assets.githubusercontent.com/object"),
            Response(200),
        ]
        with patch.object(r.http.client, "HTTPSConnection", Conn):
            self.assertEqual(
                r.get("https://api.github.com/asset", 16, asset=True), b"bytes"
            )
        Conn.replies = [Response(302, "https://attacker.invalid/object")]
        with (
            patch.object(r.http.client, "HTTPSConnection", Conn),
            self.assertRaises(r.Refusal),
        ):
            r.get("https://api.github.com/asset", 16, asset=True)

    def test_index_states_are_exact(self):
        names = list(self.m["assets"])
        wheel = next(n for n in names if n.endswith(".whl"))
        variants = {
            "absent": ([], []),
            "wheel": ([wheel], [wheel]),
            "complete": (names, names),
            "partial-conflict": ([names[1]], [names[1]]),
        }
        for label, (warehouse_names, simple_names) in variants.items():
            project = {"info": {"name": "cloudsigma"}, "releases": {"2.0.0": []}}
            if warehouse_names:
                project["releases"][self.m["version"]] = [
                    {
                        "filename": n,
                        "digests": {"sha256": self.m["assets"][n]["sha256"]},
                        "size": self.m["assets"][n]["size"],
                        "url": "https://files.pythonhosted.org/packages/" + n,
                        "yanked": False,
                    }
                    for n in warehouse_names
                ]
            simple = {
                "name": "cloudsigma",
                "versions": (["2.0.0"] if not simple_names else [self.m["version"]]),
                "files": [
                    {
                        "filename": n,
                        "url": "https://files.pythonhosted.org/packages/" + n,
                    }
                    for n in simple_names
                ],
            }
            with (
                patch.object(r, "obj", lambda _url, p=project: p),
                patch.object(
                    r,
                    "get",
                    lambda url, *args, **_kw: (
                        json.dumps(simple).encode()
                        if "simple/cloudsigma" in url
                        else self.blobs[next(n for n in self.blobs if url.endswith(n))]
                    ),
                ),
            ):
                for state in ("absent", "wheel", "complete"):
                    with self.subTest(view=label, expected=state):
                        if label == state:
                            r.vacancy(self.m, state=state)
                        else:
                            with self.assertRaises(r.Refusal):
                                r.vacancy(self.m, state=state)


class PromotionTests(unittest.TestCase):
    def setUp(self):
        self.m, self.blobs = fixture()
        self.root = Path(self.enter_temp())
        self.master = "b" * 40
        self.event = self.root / "event.json"
        self.manifest = self.root / "final.json"
        self.manifest.write_text(json.dumps(self.m))
        self.push = dict(ref="refs/heads/master", before=self.m["commit"], after=self.master,
                         created=False, deleted=False, forced=False)
        self.event.write_text(json.dumps(self.push))
        self.env = dict(PYPI_PROMOTER_LOGIN="synthetic-promoter", PYPI_PROMOTER_ID="900001",
                        GITHUB_REPOSITORY=r.REPO, GITHUB_REPOSITORY_ID=str(r.REPO_ID),
                        GITHUB_REPOSITORY_OWNER_ID=str(r.ORG_ID), GITHUB_ACTOR="synthetic-promoter",
                        GITHUB_TRIGGERING_ACTOR="synthetic-promoter", GITHUB_ACTOR_ID="900001",
                        GITHUB_RUN_ATTEMPT="1", GITHUB_REF_PROTECTED="true", GITHUB_SHA=self.master,
                        GITHUB_REF_NAME="master", GITHUB_REF="refs/heads/master", GITHUB_EVENT_NAME="push",
                        GITHUB_WORKFLOW_REF=r.REPO + "/" + r.WORKFLOW + "@refs/heads/master",
                        GITHUB_WORKFLOW_SHA=self.master, GITHUB_EVENT_PATH=str(self.event))
        self.skipped = self.partial = False
        self.folder = self.root / "release-assets"
        for guard in (patch.object(socket, "socket", NoSocket), patch.dict(os.environ, self.env),
                      patch.object(r.time, "sleep"), patch.object(r, "obj", self.api),
                      patch.object(r, "verify", return_value=self.blobs),
                      patch.object(r, "get", return_value=b'{"message":"Not Found"}'),
                      patch.object(r, "vacancy")):
            guard.start()
            self.addCleanup(guard.stop)

    def enter_temp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return tmp.name

    def api(self, url):
        if url.endswith("/pulls?per_page=100"):
            repo = dict(id=r.REPO_ID)
            return [dict(number=12345, merged_at="synthetic", merge_commit_sha=self.master, state="closed",
                         user=dict(id=r.ACTOR_ID, login=r.ACTOR, type="User"), head=dict(repo=repo, sha="synthetic-head", ref="promotion"),
                         base=dict(repo=repo, ref="master", sha=self.m["commit"]))]
        if url.endswith("/pulls/12345"):
            repo = dict(id=r.REPO_ID)
            return dict(number=12345, merged_at="synthetic", merge_commit_sha=self.master, state="closed",
                        user=dict(id=r.ACTOR_ID, login=r.ACTOR, type="User"), merged_by=dict(login="synthetic-promoter", id=900001, type="User"),
                        head=dict(repo=repo, sha="synthetic-head", ref="promotion"),
                        base=dict(repo=repo, ref="master", sha=self.m["commit"]))
        if url == r.API + "/commits/" + self.master:
            return dict(parents=[dict(sha=self.m["commit"])],
                        files=[dict(filename=r.MANIFEST, status="added")])
        for kind, pin in self.m["qualification"].items():
            rid = pin["run_id"]
            prefix = r.API + "/actions/runs/" + str(rid)
            path, wid, trigger = r.QUALIFIERS[kind]
            if url == prefix:
                run_actor = dict(id=r.ACTOR_ID, login=r.ACTOR, type="User")
                return dict(id=rid, workflow_id=wid, path=path, event=trigger,
                            actor=run_actor, triggering_actor=run_actor.copy(),
                            head_sha=self.m["commit"], run_attempt=1)
            if url == prefix + "/attempts/1/jobs?per_page=100":
                jobs = [dict(name=name, status="completed", conclusion="success", head_sha=self.m["commit"],
                             run_id=rid, steps=[dict(name=label, conclusion="skipped" if self.skipped else "success")
                                                for label in labels]) for name, labels in r.JOB_STEPS[kind].items()]
                return dict(total_count=len(jobs), jobs=jobs[:-1] if self.partial else jobs)
        raise AssertionError("unexpected URL")

    def command(self, cmd):
        with patch.object(r.sys, "argv", ["release_pypi.py", cmd, str(self.manifest), str(self.folder)]):
            r.main()

    def test_cli_happy_path_and_no_restage(self):
        self.command("verify")
        self.command("split")
        self.assertEqual({p.name for p in self.folder.iterdir()}, {"wheel", "sdist"})
        for name, value in self.blobs.items():
            kind = "wheel" if name.endswith(".whl") else "sdist"
            self.assertEqual((self.folder / kind / name).read_bytes(), value)
        with self.assertRaises(FileExistsError):
            self.command("split")
        with patch.object(r, "public_state") as state:
            self.command("wheel")
            state.assert_called_once_with(self.m, "wheel")
            self.command("complete")
            state.assert_called_with(self.m, "complete")

    def test_run_verify_binds_exact_context_to_full_verifier(self):
        with patch.object(r, "official_evidence"), patch.object(r, "public_state"), \
                patch.object(r, "verify", wraps=r.verify) as full_verify:
            r.run_verify(self.m)
        full_verify.assert_called_once_with(
            self.m, self.master, 900001, 1, "push", "master",
            r.REPO + "/" + r.WORKFLOW + "@refs/heads/master", self.master,
            workflow_sha=self.master, protected=True,
        )

    def test_ordinary_merge_wrong_actor_and_manual_publish_refused(self):
        for change in (dict(GITHUB_TRIGGERING_ACTOR="other"), dict(GITHUB_REF_PROTECTED="false"),
                       dict(GITHUB_REPOSITORY_ID="12"), dict(GITHUB_WORKFLOW_SHA="c" * 40),
                       dict(GITHUB_EVENT_NAME="workflow_dispatch")):
            with self.subTest(change=change), patch.dict(os.environ, change), self.assertRaises(r.Refusal):
                self.command("split")
        for change in (dict(before="d" * 40), dict(forced=True), dict(deleted=True)):
            self.event.write_text(json.dumps(dict(self.push, **change)))
            with self.assertRaises(r.Refusal):
                self.command("verify")
        self.assertFalse(self.folder.exists())

    def test_role_separation_and_pr_identity_guards(self):
        self.command("verify")  # full positive synthetic manifest-push path
        for key, value in (("GITHUB_ACTOR", "rjcloudsigma"),
                           ("GITHUB_TRIGGERING_ACTOR", "rjcloudsigma"),
                           ("GITHUB_ACTOR_ID", "900002")):
            original = os.environ[key]
            os.environ[key] = value
            try:
                with self.subTest(run_identity=key), self.assertRaises(r.Refusal):
                    self.command("verify")
            finally:
                os.environ[key] = original
        for login, ident in (("", "900001"), ("synthetic-promoter", ""),
                             ("synthetic-promoter", "900002"), ("synthetic-promoter", "0900001"),
                             ("rjcloudsigma", "8023624"), ("synthetic-promoter", "8023624")):
            with self.subTest(login=login, ident=ident), patch.dict(
                    os.environ, {"PYPI_PROMOTER_LOGIN": login, "PYPI_PROMOTER_ID": ident}), \
                    self.assertRaises(r.Refusal):
                self.command("verify")
        for key, value in (("merged_by", dict(login=r.ACTOR, id=r.ACTOR_ID, type="User")),
                           ("merged_by", dict(login="synthetic-promoter", id=900001, type="Bot")),
                           ("user", dict(id=900001))):
            response = self.api(r.API + "/pulls/12345")
            response[key] = value
            with patch.object(r, "obj", side_effect=lambda url, obj=response:
                              obj if url.endswith("/pulls/12345") else self.api(url)), \
                    self.subTest(pr_field=key, value=value), self.assertRaises(r.Refusal):
                r.official_evidence(self.m, self.master, "push")

    def test_manual_rehearsal_needs_no_promoter_assignment(self):
        for k, v in {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": r.ACTOR,
                     "GITHUB_TRIGGERING_ACTOR": r.ACTOR, "GITHUB_ACTOR_ID": str(r.ACTOR_ID)}.items():
            os.environ[k] = v
        with patch.dict(os.environ, {"VERIFY_ONLY": "true", "PYPI_PROMOTER_LOGIN": "",
                                     "PYPI_PROMOTER_ID": "", "GITHUB_EVENT_NAME": "workflow_dispatch",
                                     "GITHUB_ACTOR": r.ACTOR, "GITHUB_TRIGGERING_ACTOR": r.ACTOR,
                                     "GITHUB_ACTOR_ID": str(r.ACTOR_ID), "GITHUB_REF_NAME": "master"}):
            self.command("verify")

    def test_qualification_jobs_are_not_optional(self):
        self.partial = True
        with self.assertRaises(r.Refusal):
            self.command("verify")
        self.partial, self.skipped = False, True
        with self.assertRaises(r.Refusal):
            self.command("verify")
        self.m["qualification"]["live_qa"]["workflow"] = ".github/workflows/another.yml"
        with self.assertRaises(r.Refusal):
            r.validate(self.m)

    def test_missing_wheel_or_changed_sdist_refuses_source_upload(self):
        self.command("split")
        with patch.object(r, "public_state", side_effect=r.Refusal("missing wheel")) as outcome:
            with self.assertRaises(r.Refusal):
                self.command("wheel")
            self.assertEqual(outcome.call_count, 4)
        item, = (self.folder / "sdist").iterdir()
        item.write_bytes(b"corrupt")
        with patch.object(r, "public_state"), self.assertRaises(r.Refusal):
            self.command("wheel")

    def test_public_state_requires_target_hash_and_exact_inventory(self):
        name = next(n for n in self.blobs if n.endswith(".whl"))
        pin = self.m["assets"][name]
        data = dict(filename=name, size=pin["size"], yanked=False, url="https://files.pythonhosted.org/" + name)
        entry = dict(data, hashes=dict(sha256=pin["sha256"]))
        doc = dict(info=dict(name="cloudsigma", version=self.m["version"]),
                   urls=[dict(data, digests=dict(sha256=pin["sha256"]))])
        with patch.object(r, "obj", return_value=doc), patch.object(r, "get") as fetch:
            fetch.return_value = json.dumps(dict(files=[entry])).encode()
            r.public_state(self.m, "wheel")
            for change in (dict(yanked=True), dict(hashes={"sha256": "0" * 64}), dict(size=99999)):
                fetch.return_value = json.dumps(dict(files=[dict(entry, **change)])).encode()
                with self.assertRaises(r.Refusal):
                    r.public_state(self.m, "wheel")
            with self.assertRaises(r.Refusal):
                r.public_state(self.m, "complete")
            fetch.return_value = b'{"message":"Not the expected response"}'
            with self.assertRaises(r.Refusal):
                r.public_state(self.m, "absent")

    def test_workflow_permissions_and_staging_commands(self):
        workflow = (Path(__file__).resolve().parents[1] / r.WORKFLOW).read_text()
        verify, rest = workflow.split("\n  publish:\n")
        publish, reconcile = rest.split("\n  reconcile:\n")
        self.assertEqual(workflow.count("id-token: write"), 1)
        self.assertNotIn("id-token", verify + reconcile)
        self.assertNotIn("actions/checkout", publish + reconcile)
        self.assertNotIn("secrets.", workflow)
        self.assertIn("needs: verify", publish)
        self.assertIn("environment: pypi", publish)
        self.assertIn("github.event_name == 'push'", publish)
        self.assertIn("paths: [releases/pypi/final.json]", verify)
        self.assertNotIn('mkdir -m 700 "$GITHUB_WORKSPACE/release-assets"', publish)
        self.assertIn('split "$root/final.json" "$GITHUB_WORKSPACE/release-assets"', publish)
        self.assertEqual(publish.count("pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086"), 2)
        self.assertLess(publish.index("packages-dir: release-assets/wheel"), publish.index(' wheel "$root/'))
        self.assertLess(publish.index(' wheel "$root/'), publish.index("packages-dir: release-assets/sdist"))
        self.assertIn("always()", reconcile)
        self.assertIn(' complete "$root/final.json"', reconcile)
        self.assertEqual(workflow.count(hashlib.sha256(Path(r.__file__).read_bytes()).hexdigest()), 3)


if __name__ == "__main__":
    unittest.main()
