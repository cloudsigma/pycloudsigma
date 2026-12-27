"""Network-free checks of the source-only transition, using GitHub's actual record shapes."""

import copy
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("finish", Path(__file__).with_name("finish_pypi_313.py"))
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)
r = f.r
OWNER = dict(login="rjcloudsigma", id=8023624, type="User")
PROMOTER = dict(login="snowcrash-cs", id=258657445, type="User")
BASE, HEAD, MERGE = "a" * 40, "b" * 40, "c" * 40
START = "2026-12-27T11:53:57Z"
TIMELY = "2026-12-27T12:23:26Z"
LATE = "2026-12-27T13:46:49Z"


def status(state, stamp, ident):
    return dict(
        id=ident,
        context="next/live-read",
        state=state,
        created_at=stamp,
        description="next-read-v1 PR 90135 candidate 201/1 live 202/1",
        target_url="https://github.com/cloudsigma/pycloudsigma/actions/runs/202/attempts/1",
        creator=dict(id=41898282, login="github-actions[bot]", type="Bot"),
    )


def step(name, begin="11:54:20", end="11:55:00"):
    return dict(
        name=name,
        status="completed",
        conclusion="success",
        started_at=f"2026-12-27T{begin}Z",
        completed_at=f"2026-12-27T{end}Z",
    )


class WindowTests(unittest.TestCase):
    def setUp(self):
        offline = patch("socket.socket", side_effect=AssertionError("network forbidden"))
        offline.start()
        self.addCleanup(offline.stop)
        self.pr = dict(number=90135, merged_at=TIMELY, head=dict(sha=HEAD))
        self.statuses = [
            status("success", "2026-12-27T11:54:55Z", 2),
            status("pending", "2026-12-27T11:54:26Z", 1),
        ]
        self.data = {
            f"/commits/{HEAD}/statuses?per_page=100": self.statuses,
            f"/actions/workflows/467366249/runs?event=workflow_dispatch&head_sha={BASE}&per_page=100": dict(
                total_count=1, workflow_runs=[dict(id=203)]
            ),
        }

        def add(run_id, wid, path, event, title, start, end, steps):
            sha, branch = (HEAD, f.FINAL_BRANCH) if run_id == 201 else (BASE, "master")
            pathkey = f"/actions/runs/{run_id}"
            self.data[pathkey] = dict(
                id=run_id,
                workflow_id=wid,
                path=".github/workflows/" + path,
                event=event,
                display_title=title,
                head_branch=branch,
                head_sha=sha,
                run_attempt=1,
                actor=OWNER,
                triggering_actor=OWNER,
                repository={"id": 10505964},
                head_repository={"id": 10505964},
                run_started_at=start,
                updated_at=end,
                status="completed",
                conclusion="success",
            )
            self.data[pathkey + "/attempts/1/jobs?per_page=100"] = dict(
                total_count=len(steps),
                jobs=[
                    dict(
                        run_id=run_id,
                        run_attempt=1,
                        head_branch=branch,
                        head_sha=sha,
                        name=name,
                        status="completed",
                        conclusion="success",
                        steps=items,
                    )
                    for name, items in steps.items()
                ],
            )

        add(
            201,
            466967392,
            "next-candidate.yml",
            "pull_request",
            f"N1 90135 {BASE} {HEAD}",
            START,
            "2026-12-27T11:54:14Z",
            {
                "NEXT candidate contract": [
                    step(n, "11:54:02", "11:54:10")
                    for n in (
                        "Verify exact candidate",
                        "Build and install candidate wheel from sdist",
                        "Exercise installed SDK against synthetic next-read-v1",
                    )
                ]
            },
        )
        add(
            202,
            467033231,
            "next-live.yml",
            "workflow_run",
            f"NEXT live {HEAD} 201/1",
            "2026-12-27T11:54:15Z",
            "2026-12-27T11:55:01Z",
            {
                "begin": [step("Publish pending on verified PR head", "11:54:21", "11:54:27")],
                "probe": [
                    step("Validate successful candidate attempt"),
                    step("Fixed authenticated NEXT reads"),
                ],
                "finish": [step("Finalize verified PR status", "11:54:51", "11:54:59")],
            },
        )
        add(
            203,
            467366249,
            "next-preflight.yml",
            "workflow_dispatch",
            "Manual NEXT preflight",
            "2026-12-27T11:56:11Z",
            "2026-12-27T11:56:42Z",
            {
                "admission": [
                    step(
                        "Run echo 'Trusted master admitted; no provider access requested.'",
                        "11:56:17",
                        "11:56:18",
                    )
                ],
                "verify": [step("Verify reviewed evidence from trusted master", "11:56:25", "11:56:40")],
            },
        )

    def check(self, data=None):
        with patch.object(r, "obj", side_effect=(data or self.data).__getitem__):
            f.on_time(self.pr, BASE, f.when("2026-12-27T11:49:00Z"))

    def test_on_time_uses_merge_not_approval(self):
        self.check()

    def test_133_late_cutoff_and_early_merge_refused(self):
        for timestamp in (LATE, "2026-12-27T12:23:27Z", "2026-12-27T11:53:56Z", "2026-12-27T11:56:41Z"):
            with self.subTest(timestamp=timestamp), self.assertRaises(r.Refusal):
                self.pr["merged_at"] = timestamp
                self.check()

    def test_unsuccessful_missing_or_extra_status_refused(self):
        for rows in (
            self.statuses[:1],
            self.statuses[::-1],
            self.statuses + self.statuses[:1],
            [dict(self.statuses[0], state="failure"), self.statuses[1]],
        ):
            with self.subTest(row_count=len(rows)), self.assertRaises(r.Refusal):
                self.check({**self.data, f"/commits/{HEAD}/statuses?per_page=100": rows})

    def test_wrong_bot_url_context_or_attempt_refused(self):
        for fields in (
            {"creator": OWNER},
            {"creator": dict(self.statuses[0]["creator"], type="User")},
            {"target_url": "https://example.org/attempts/1"},
            {"context": "next-read-v1"},
            {"created_at": "2026-12-27T11:54:49Z"},
            {"description": "next-read-v1 PR 90135 candidate 201/2 live 202/1"},
        ):
            with self.subTest(fields=fields), self.assertRaises(r.Refusal):
                self.check(
                    {
                        **self.data,
                        f"/commits/{HEAD}/statuses?per_page=100": [
                            dict(self.statuses[0], **fields),
                            self.statuses[1],
                        ],
                    }
                )

    def test_mismatched_jobs_and_timestamps_refused(self):
        for run, change in (
            (201, dict(head_sha=BASE)),
            (201, dict(display_title="wrong")),
            (201, dict(run_attempt=2)),
            (202, dict(triggering_actor=PROMOTER)),
            (202, dict(head_sha=HEAD)),
            (202, dict(display_title="wrong")),
            (203, dict(run_started_at="2026-12-27T11:54:12Z")),
            (203, dict(updated_at=LATE)),
            (203, dict(actor=PROMOTER)),
        ):
            with self.subTest(run=run, change=change), self.assertRaises(r.Refusal):
                data = copy.deepcopy(self.data)
                data[f"/actions/runs/{run}"].update(change)
                self.check(data)

    def test_no_skipped_step_can_substitute(self):
        for run in (201, 202, 203):
            with self.subTest(run=run), self.assertRaises(r.Refusal):
                data = copy.deepcopy(self.data)
                data[f"/actions/runs/{run}/attempts/1/jobs?per_page=100"]["jobs"][-1]["steps"][0][
                    "conclusion"
                ] = "skipped"
                self.check(data)

    def test_no_ambiguous_preflight(self):
        with self.assertRaises(r.Refusal):
            self.data[
                f"/actions/workflows/467366249/runs?event=workflow_dispatch&head_sha={BASE}&per_page=100"
            ]["total_count"] = 2
            self.check()

    def test_manifest_and_guard_are_separate(self):
        f.guard_scope(
            {
                ".github/workflows/pypi-release.yml": "modified",
                "ci/finish_pypi_313.py": "added",
                "ci/test_finish_pypi_313.py": "added",
            }
        )
        f.final_scope({"releases/pypi/final.json": "added"})
        for bad in (
            {"releases/pypi/final.json": "modified"},
            {**f.FINAL_FILES, "extra": "added"},
            f.GUARD_FILES,
        ):
            with self.assertRaises(r.Refusal):
                f.final_scope(bad)
        with self.assertRaises(r.Refusal):
            f.guard_scope(f.FINAL_FILES)

    def test_approved_author_and_independent_merger(self):
        p = dict(
            state="closed",
            merged=True,
            merged_at=TIMELY,
            base=dict(ref="master", sha=BASE, repo={"id": 10505964}),
            head=dict(ref=f.FINAL_BRANCH, sha=HEAD, repo={"id": 10505964}),
            user=OWNER,
            merged_by=PROMOTER,
            merge_commit_sha=MERGE,
            commits=1,
        )

        def check(pr):
            return f.check_pr_detail(pr, MERGE, BASE, f.FINAL_BRANCH, r.PR_AUTHOR, r.MERGER)

        self.assertEqual(check(p), f.when(TIMELY))
        for fields in (
            dict(commits=2),
            dict(merge_commit_sha=HEAD),
            dict(merged_by=OWNER),
            dict(user=PROMOTER),
            dict(head=dict(p["head"], ref="other")),
        ):
            with self.assertRaises(r.Refusal):
                check(dict(p, **fields))

    def test_push_predecessor_is_guard_not_rejected_commit(self):
        p = dict(
            before=BASE, after=MERGE, ref="refs/heads/master", forced=False, deleted=False, created=False
        )
        self.assertEqual(f.validate_push_event(p, MERGE), BASE)
        for fields in (
            dict(before=f.GUARD_BASE),
            dict(before=r.INCIDENT),
            dict(before="0" * 40),
            dict(forced=True),
            dict(deleted=True),
            dict(created=True),
            dict(after=BASE),
        ):
            with self.assertRaises(r.Refusal):
                f.validate_push_event(dict(p, **fields), MERGE)

    def test_prior_rejection_requires_reviewer_environment_and_zero_steps(self):
        jobs = {
            "verify": dict(id=f.OLD_VERIFY, conclusion="success"),
            "publish": dict(id=f.OLD_PUBLISH, conclusion="failure", steps=[]),
            "reconcile": dict(id=f.OLD_RECONCILE, conclusion="failure"),
        }
        review = dict(user=OWNER, state="rejected", environments=[dict(name="pypi", id=32096473874)])
        with patch.object(
            r, "workflow_run", return_value=dict(status="completed", conclusion="failure")
        ) as old, patch.object(r, "jobs", return_value=jobs), patch.object(
            r, "obj", return_value=[review]
        ) as response:
            f.validate_old_incident()
            self.assertEqual(
                old.call_args.args[:2], (52117825196, "ec7d2aa044c5f5a2f52ab9ddb1e2f011e7a5216e")
            )
            for bad in (
                [],
                [review, review],
                [dict(review, user=PROMOTER)],
                [dict(review, state="approved")],
                [dict(review, environments=[dict(name="pypi", id=1)])],
            ):
                response.return_value = bad
                with self.assertRaises(r.Refusal):
                    f.validate_old_incident()
            response.return_value = [review]
            jobs["publish"]["steps"] = [{"name": "ran"}]
            with self.assertRaises(r.Refusal):
                f.validate_old_incident()


if __name__ == "__main__":
    unittest.main()
