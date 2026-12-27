"""Offline synthetic controls for the temporary 3.1.3 source recovery gate."""

import hashlib
import importlib.util
from unittest.mock import patch
import os
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("recover_pypi_313", HERE / "recover_pypi_313.py")
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)


class GateTests(unittest.TestCase):
    def test_manifest_and_helper_pins_are_fixed(self):
        self.assertEqual(len(r.MANIFEST_SHA), 64)
        self.assertEqual(len(r.HELPER_SHA), 64)
        self.assertEqual(r.SDIST_SHA, "2b78faaa1a38451d1e3f75bf32bb13a86cb576305816f54dcf1ad1d3f2a5d8f1")

    def test_context_rejects_wrong_actor_and_attempt(self):
        old = dict(os.environ)
        try:
            os.environ.update(
                {
                    "GITHUB_REPOSITORY": r.REPO,
                    "GITHUB_REPOSITORY_ID": "10505964",
                    "GITHUB_REPOSITORY_OWNER_ID": "2410618",
                    "GITHUB_REF": "refs/heads/master",
                    "GITHUB_REF_NAME": "master",
                    "GITHUB_REF_PROTECTED": "true",
                    "GITHUB_WORKFLOW_REF": r.REPO + "/.github/workflows/pypi-release.yml@refs/heads/master",
                    "GITHUB_RUN_ATTEMPT": "2",
                    "GITHUB_EVENT_NAME": "push",
                    "GITHUB_SHA": "a" * 40,
                    "GITHUB_WORKFLOW_SHA": "a" * 40,
                    "GITHUB_ACTOR": r.PROMOTER[0],
                    "GITHUB_TRIGGERING_ACTOR": r.PROMOTER[0],
                    "GITHUB_ACTOR_ID": str(r.PROMOTER[1]),
                    "PYPI_PROMOTER_LOGIN": r.PROMOTER[0],
                    "PYPI_PROMOTER_ID": str(r.PROMOTER[1]),
                    "GITHUB_EVENT_PATH": "/nonexistent",
                }
            )
            with self.assertRaises(r.Refusal):
                r.check_context()
            os.environ["GITHUB_RUN_ATTEMPT"] = "1"
            os.environ["GITHUB_ACTOR"] = "attacker"
            with self.assertRaises(r.Refusal):
                r.check_context()
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_pr_wrong_author_merger_or_head_rejected(self):
        p = {
            "state": "closed",
            "merged_at": "now",
            "base": {"ref": "master", "repo": {"id": 10505964}},
            "user": {"login": r.PR_AUTHOR[0], "id": r.PR_AUTHOR[1], "type": "User"},
            "merged_by": {"login": r.MERGER[0], "id": r.MERGER[1], "type": "User"},
            "merge_commit_sha": "a" * 40,
            "head": {"sha": "a" * 40},
        }
        old = dict(os.environ)
        os.environ["GITHUB_SHA"] = "a" * 40
        try:
            r.check_pr(p, True)
            p["merged_by"]["id"] += 1
            with self.assertRaises(r.Refusal):
                r.check_pr(p, True)
            p["merged_by"]["id"] = r.MERGER[1]
            p["user"]["login"] = "bad"
            with self.assertRaises(r.Refusal):
                r.check_pr(p, True)
            p["user"]["login"] = r.PR_AUTHOR[0]
            p["merge_commit_sha"] = "b" * 40
            with self.assertRaises(r.Refusal):
                r.check_pr(p, True)
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_push_event_mutations_refused(self):
        good = {
            "ref": "refs/heads/master",
            "before": r.INCIDENT,
            "after": "a" * 40,
            "forced": False,
            "deleted": False,
            "created": False,
        }
        r.validate_event(good, "a" * 40)
        for key, value in (
            ("before", "b" * 40),
            ("after", "c" * 40),
            ("forced", True),
            ("deleted", True),
            ("created", True),
            ("ref", "refs/heads/other"),
        ):
            bad = dict(good)
            bad[key] = value
            with self.assertRaises(r.Refusal):
                r.validate_event(bad, "a" * 40)

    def test_recovery_scope_exact(self):
        good = {
            ".github/workflows/pypi-release.yml": "modified",
            "releases/pypi/final.json": "removed",
            "ci/recover_pypi_313.py": "added",
            "ci/test_recover_pypi_313.py": "added",
        }
        r.validate_pr_scope(good)
        for bad in (
            {**good, "pyproject.toml": "modified"},
            {k: v for k, v in good.items() if k != "releases/pypi/final.json"},
            {**good, "releases/pypi/final.json": "modified"},
        ):
            with self.assertRaises(r.Refusal):
                r.validate_pr_scope(bad)

    def test_wrong_source_bytes_refused(self):
        with self.assertRaises(r.Refusal):
            r.validate_asset(b"wrong")

    def test_stage_scope_has_no_wheel_and_is_exclusive(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "release-assets"
            root.mkdir()
            sd = root / "sdist"
            sd.mkdir()
            f = sd / "cloudsigma-3.1.3.tar.gz"
            with f.open("xb") as out:
                out.write(b"source")
            with self.assertRaises(FileExistsError):
                with f.open("xb") as out:
                    out.write(b"overwrite")
            self.assertFalse((root / "wheel").exists())
            self.assertEqual(f.read_bytes(), b"source")

    def test_duplicate_json_keys_refused(self):
        with self.assertRaises(r.Refusal):
            r.pairs([("x", 1), ("x", 2)])

    def test_incident_scope_constant(self):
        self.assertEqual(r.INCIDENT, "ebe83b1f41d503f4c432382d0b035a7e05aa1016")
        self.assertEqual(r.SOURCE, "b2607c8d94bf4c1b4b1cd99210c0a632e96e4e16")
        self.assertEqual(r.ASSET_ID, 951690677)


class RecoveryBoundaryTests(unittest.TestCase):
    def setUp(self):
        network = patch("socket.socket", side_effect=AssertionError("unexpected network"))
        network.start()
        self.addCleanup(network.stop)

    def test_stage_real_exclusive_directory_and_checksum(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"GITHUB_WORKSPACE": td}):
            root = Path(td).resolve() / "release-assets"
            data = b"X" * 51364
            pin = hashlib.sha256(data).hexdigest()
            manifest = {"assets": {r.SDIST: {"sha256": pin, "size": len(data)}}}
            with self.assertRaises(r.Refusal):
                r.stage(root, data, manifest)
            self.assertFalse(root.exists())
            with patch.object(r, "SDIST_SHA", pin):
                with self.assertRaises(r.Refusal):
                    r.stage(root.parent / "elsewhere", data, manifest)
                r.stage(root, data, manifest)
                self.assertEqual(list(root.iterdir()), [root / "sdist"])
                self.assertEqual(list((root / "sdist").iterdir()), [root / "sdist" / r.SDIST])
                self.assertEqual((root / "sdist" / r.SDIST).read_bytes(), data)
                with self.assertRaises(r.Refusal):
                    r.stage(root, data, manifest)
                self.assertFalse((root / "wheel").exists())

    def test_stage_refuses_symlinks(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"GITHUB_WORKSPACE": td}):
            root = Path(td).resolve() / "release-assets"
            root.symlink_to(root.parent / "missing")
            with self.assertRaisesRegex(r.Refusal, "stage destination"):
                r.stage(root, b"not reached", {})
            self.assertFalse((root.parent / "missing").exists())

    def test_unexpected_index_cannot_reach_staging(self):
        for failure in ("source already present", "wheel changed", "file yanked"):
            with self.subTest(failure=failure), patch.object(
                r.original, "public_state", side_effect=r.Refusal(failure)
            ) as verify, patch.object(r.original, "obj") as fetch:
                with self.assertRaisesRegex(r.Refusal, failure):
                    r.wheel_only({})
                verify.assert_called_once_with({}, "wheel")
                fetch.assert_not_called()

    def test_tampered_attestation_fails_with_valid_public_description(self):
        rows = [{"filename": str(i), "digests": {"sha256": str(i)}} for i in range(13)]
        inventory = {row["filename"]: row["digests"]["sha256"] for row in rows}
        project = {"info": {"version": "3.1.3"}, "releases": {"old": rows, "3.1.3": [{"filename": r.WHEEL}]}}
        bundle = {
            "publisher": {
                "kind": "GitHub",
                "repository": r.REPO,
                "workflow": "pypi-release.yml",
                "environment": None,
            },
            "attestations": [{"changed": True}],
        }
        with patch.object(r.original, "public_state"), patch.object(
            r, "PRIOR_SHA", r.digest(inventory)
        ), patch.object(
            r.original, "obj", side_effect=[project, {"version": 1, "attestation_bundles": [bundle]}]
        ):
            with self.assertRaisesRegex(r.Refusal, "wheel attestation changed"):
                r.wheel_only({})

    def test_incident_not_skipped_or_wrong_job_cannot_authorize(self):
        old = {
            "parents": [{"sha": r.SOURCE}],
            "files": [{"filename": r.original.MANIFEST, "status": "added"}],
        }
        original_jobs = {
            "verify": {"id": 161091429904, "conclusion": "success"},
            "publish": {
                "id": 161091521251,
                "conclusion": "failure",
                "steps": [{"name": "Publish verified source distribution", "conclusion": "success"}],
            },
            "reconcile": {"id": 161092787494, "conclusion": "failure"},
        }
        with patch.object(r, "signed_commit", return_value=old), patch.object(
            r, "associated_pr"
        ), patch.object(
            r, "workflow_run", return_value={"status": "completed", "conclusion": "failure"}
        ), patch.object(
            r, "jobs", return_value=original_jobs
        ):
            with self.assertRaisesRegex(r.Refusal, "wheel-only stop"):
                r.incident()
            original_jobs["publish"]["id"] += 1
            with self.assertRaisesRegex(r.Refusal, "incident jobs"):
                r.incident()

    def test_unrelated_or_two_parent_merge_rejected(self):
        repo = {
            "id": 10505964,
            "full_name": r.REPO,
            "owner": {"id": 2410618},
            "default_branch": "master",
            "fork": False,
        }
        for parents in ([], [{"sha": r.SOURCE}], [{"sha": r.INCIDENT}, {"sha": r.SOURCE}]):
            with self.subTest(parents=parents), patch.object(r, "obj", return_value=repo), patch.object(
                r, "protected_master"
            ), patch.object(r, "signed_commit", return_value={"parents": parents, "files": [{}] * 4}):
                with self.assertRaisesRegex(r.Refusal, "recovery topology"):
                    r.recovery_commit("f" * 40)

    def test_wrong_official_actor_replay_and_ref_refused(self):
        user = {"login": "snowcrash-cs", "id": 258657445, "type": "User"}
        run = {
            "id": 123,
            "workflow_id": 467989917,
            "path": r.original.WORKFLOW,
            "event": "push",
            "run_attempt": 1,
            "head_sha": "a" * 40,
            "head_branch": "master",
            "repository": {"id": 10505964},
            "head_repository": {"id": 10505964},
            "actor": user,
            "triggering_actor": user,
        }
        for change in (
            {"run_attempt": 2},
            {"head_branch": "dev"},
            {"event": "workflow_dispatch"},
            {"triggering_actor": dict(user, id=8023624)},
            {"actor": dict(user, type="Bot")},
            {"head_repository": {"id": 1}},
        ):
            with self.subTest(change=change), patch.object(r, "obj", return_value=dict(run, **change)):
                with self.assertRaises(r.Refusal):
                    r.workflow_run(123, "a" * 40, r.PROMOTER, r.original.WORKFLOW, 467989917, "push")

    def test_no_upload_or_other_cli_modes(self):
        for args in (["upload"], ["stage", "pin"], ["verify", "pin", "out"], ["publish", "a", "b"]):
            with self.subTest(args=args), self.assertRaisesRegex(r.Refusal, "usage"):
                r.main(["gate", *args])


if __name__ == "__main__":
    unittest.main()
