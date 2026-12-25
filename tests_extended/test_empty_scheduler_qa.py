"""Synthetic, network-denied lifecycle checks for disabled schedulers."""

import json
import os
import unittest
from unittest.mock import patch
import uuid

import requests
from urllib3.response import HTTPResponse
import io

from ci import run_next_extended as qa
from tests_extended.test_next_extended import AUTH, CONTEXT, OWNER, Provider


class SchedulerProvider(Provider):
    def __init__(self):
        super().__init__()
        self.drive_reads = 0
        self.scheduler = None
        self.owner = OWNER

    def send(self, request, **kwargs):
        from urllib.parse import urlsplit
        parts = urlsplit(request.url).path.removeprefix("/api/2.0/").strip("/").split("/")
        kind, method = parts[0], request.method
        if kind == "drives" and method == "GET":
            self.drive_reads += 1
            reply = {"meta": {"limit": 1, "offset": 0, "total_count": 0}, "objects": []}
            wire = requests.Response()
            wire.url, wire.request, wire.status_code = request.url, request, 200
            wire.headers["Content-Type"] = "application/json; charset=utf-8"
            wire.raw = HTTPResponse(body=io.BytesIO(json.dumps(reply).encode()), preload_content=False)
            self.calls.append((method, request.url))
            return wire
        if kind == "profile":
            reply = {"uuid": OWNER}
            wire = requests.Response()
            wire.url, wire.request, wire.status_code = request.url, request, 200
            wire.headers["Content-Type"] = "application/json; charset=utf-8"
            wire.raw = HTTPResponse(body=io.BytesIO(json.dumps(reply).encode()), preload_content=False)
            self.calls.append((method, request.url))
            return wire
        if kind == "backupschedulers":
            if method == "POST":
                body = json.loads(request.body)
                self.writes.append((kind, method, body))
                key = str(uuid.uuid4())
                self.scheduler = dict(body, uuid=key, owner={"uuid": OWNER, "resource_uri": "/api/2.0/user/%s/" % OWNER},
                                      resource_uri="/api/2.0/backupschedulers/%s/" % key,
                                      tags=[], grantees=[], remote_location="")
                reply, code = {"objects": [self.scheduler]}, 201
            elif method == "PUT":
                body = json.loads(request.body)
                self.writes.append((kind, method, body))
                self.scheduler.update(body)
                reply, code = self.scheduler, 200
            elif method == "DELETE":
                self.writes.append((kind, method, None))
                self.scheduler = None
                reply, code = None, 204
            elif self.scheduler is None:
                reply, code = [{"error_type": "notexist", "error_message": "missing", "error_point": None}], 404
            else:
                reply, code = self.scheduler, 200
            wire = requests.Response()
            wire.url, wire.request, wire.status_code = request.url, request, code
            wire.headers["Content-Type"] = "application/json; charset=utf-8"
            payload = b"" if code == 204 else json.dumps(reply).encode()
            wire.raw = HTTPResponse(body=io.BytesIO(payload), preload_content=False)
            self.calls.append((method, request.url))
            return wire
        return super().send(request, **kwargs)


class EmptySchedulerTests(unittest.TestCase):
    def setUp(self):
        self.provider = SchedulerProvider()
        self.adapter = patch.object(requests.adapters.HTTPAdapter, "send", side_effect=self.provider.send)
        self.sleep = patch.object(qa.time, "sleep")
        self.adapter.start()
        self.sleep.start()
        self.addCleanup(self.adapter.stop)
        self.addCleanup(self.sleep.stop)

    def run_scheduler(self):
        env = dict(CONTEXT, NEXT_SCENARIO="scheduler",
                   GITHUB_WORKFLOW_REF=f"{qa.REPO}/.github/workflows/next-scheduler.yml@{qa.MASTER}")
        self.run = qa.runner_for("scheduler", AUTH, self.provider.emit)
        with patch.dict(os.environ, env, clear=True):
            return self.run.lifecycle()

    def test_disabled_scheduler_lifecycle_uses_sdk_adapter_and_exact_body(self):
        self.assertTrue(self.run_scheduler())
        self.assertEqual([(k, m) for k, m, _ in self.provider.writes],
                         [("backupschedulers", m) for m in ("POST", "PUT", "DELETE")])
        self.assertEqual(self.provider.drive_reads, 6)
        self.assertEqual(self.provider.writes[0][2], dict(qa.SCHEDULER_FIELDS,
                                                         name=self.run.names["backupschedulers"][0]))
        self.assertEqual(self.provider.writes[1][2], dict(qa.SCHEDULER_FIELDS,
                                                         name=self.run.names["backupschedulers"][1]))
        self.assertFalse(self.run.pending)
        self.assertEqual(len(qa.PLAN), 14)
        self.assertEqual(sum(m == "GET" for m, _ in self.provider.calls), 18)

    def test_drive_inventory_nonempty_stops_before_post(self):
        original = self.provider.send
        def nonempty(request, **kwargs):
            if "/drives/" in request.url and request.method == "GET":
                self.provider.drive_reads += 1
                reply = {"meta": {"limit": 1, "offset": 0, "total_count": 1}, "objects": [{"uuid": str(uuid.uuid4())}]}
                wire = requests.Response()
                wire.url, wire.request, wire.status_code = request.url, request, 200
                wire.headers["Content-Type"] = "application/json"
                wire.raw = HTTPResponse(body=io.BytesIO(json.dumps(reply).encode()), preload_content=False)
                return wire
            return original(request, **kwargs)
        with patch.object(requests.adapters.HTTPAdapter, "send", side_effect=nonempty):
            self.assertFalse(self.run_scheduler())
        self.assertFalse(self.provider.writes)

    def test_duplicate_or_enabled_scheduler_ack_is_held_without_replay(self):
        self.provider.send
        original = self.provider.send
        def unsafe(request, **kwargs):
            wire = original(request, **kwargs)
            if request.method == "POST" and "/backupschedulers/" in request.url:
                # Preserve the created resource but corrupt the acknowledgement.
                wire.raw = HTTPResponse(body=io.BytesIO(json.dumps({"objects": [dict(self.provider.scheduler, is_enabled=True)]}).encode()), preload_content=False)
            return wire
        with patch.object(requests.adapters.HTTPAdapter, "send", side_effect=unsafe):
            self.assertFalse(self.run_scheduler())
        self.assertEqual([m for _, m, _ in self.provider.writes].count("POST"), 1)

    def campaign(self, mutate=None, **overrides):
        provider = SchedulerProvider()
        run = qa.runner_for("scheduler", AUTH, provider.emit)
        env = dict(CONTEXT, NEXT_SCENARIO="scheduler",
                   GITHUB_WORKFLOW_REF=f"{qa.REPO}/.github/workflows/next-scheduler.yml@{qa.MASTER}")
        env.update(overrides)
        events = []

        def send(request, **kwargs):
            wire = provider.send(request, **kwargs)
            response = wire.raw.read()
            payload = json.loads(response) if response else None
            if mutate:
                payload, wire.status_code = mutate(request, provider, payload, wire.status_code, events)
            body = b"" if payload is None else json.dumps(payload).encode()
            wire.raw = HTTPResponse(body=io.BytesIO(body), preload_content=False)
            return wire

        with patch.dict(os.environ, env, clear=True), patch.object(
                requests.adapters.HTTPAdapter, "send", side_effect=send):
            result = run.lifecycle()
        self.assertEqual(provider.events[-1]["passed"], result)
        self.assertNotIn(OWNER, json.dumps(provider.events))
        self.assertEqual([m for _, m, _ in provider.writes],
                         ["POST", "PUT", "DELETE"][:len(provider.writes)])
        return result, provider, run, events

    def test_scheduler_requires_its_own_workflow_actor_and_first_attempt(self):
        for override in (
            {"GITHUB_WORKFLOW_REF": CONTEXT["GITHUB_WORKFLOW_REF"]},
            {"GITHUB_EVENT_NAME": "schedule"}, {"NEXT_ACK": "false"},
            {"GITHUB_ACTOR_ID": "999"}, {"GITHUB_TRIGGERING_ACTOR": "untrusted"},
            {"GITHUB_RUN_ATTEMPT": "2"}, {"NEXT_AUTHORIZED_AT": "1000000000"},
            {"CLOUDSIGMA_QA_ACCOUNT_UUID": str(uuid.uuid4())},
        ):
            with self.subTest(option=next(iter(override))):
                result, provider, run, _ = self.campaign(**override)
                self.assertFalse(result)
                self.assertFalse(provider.writes)
                self.assertTrue(run.halted)
        path = qa.Path(qa.__file__).resolve().parents[1] / ".github/workflows/next-scheduler.yml"
        workflow = path.read_text()
        for required in ("workflow_dispatch:", "environment: next-qa", "group: next-qa-account",
                         "github.ref_protected", "github.workflow_sha == github.sha", "github.run_attempt == '1'",
                         "github.actor_id == '8023624'", "github.triggering_actor == 'rjcloudsigma'",
                         "NEXT_SCENARIO: scheduler", "--verify-dispatch", "persist-credentials: false"):
            self.assertIn(required, workflow)
        self.assertNotRegex(workflow, r"schedule:|pull_request|push:|: write|continue-on-error")
        self.assertNotIn("scheduler", path.with_name("next-extended.yml").read_text())

    def test_transient_drive_conflict_at_any_boundary_is_sticky(self):
        for index in range(1, 7):
            for variant in ("populated", "missing_count", "bool_count", "continued", "error", "denied"):
                def conflict(request, provider, obj, code, events):
                    if "/drives/" in request.url and provider.drive_reads == index:
                        events.append(index)
                        if variant == "populated":
                            obj["objects"] = [{"uuid": "synthetic"}]
                            obj["meta"]["total_count"] = 1
                        elif variant == "missing_count":
                            del obj["meta"]["total_count"]
                        elif variant == "bool_count":
                            obj["meta"]["total_count"] = False
                        elif variant == "continued":
                            obj["meta"]["next"] = "https://other.invalid/"
                        elif variant == "error":
                            obj["meta"]["error"] = "unexpected"
                        elif variant == "denied":
                            return {"error": "forbidden"}, 403
                    return obj, code

                with self.subTest(index=index, variant=variant):
                    result, provider, run, events = self.campaign(conflict)
                    self.assertEqual(events, [index])
                    self.assertFalse(result)
                    self.assertTrue(run.halted)
                    self.assertEqual(provider.drive_reads, index)
                    self.assertEqual(len(provider.writes), (index - 1) // 2)
                    self.assertEqual(bool(run.pending), index > 2)

    def test_transient_wrong_owner_or_policy_drift_never_grants_cleanup(self):
        for after in (1, 2):
            for field, bad in (("owner", {"uuid": str(uuid.uuid4())}), ("is_enabled", True),
                               ("is_default", True), ("enable_backup_policy_notifications", True),
                               ("enable_retention_policy_notifications", True), ("tags", ["unexpected"]),
                               ("grantees", ["unexpected"]), ("remote_location", "another"),
                               ("unknown_link", []), ("resource_uri", None), ("jobs", [{}]),
                               ("incremental_backup", {}), ("permissions", ["write"])):
                def conflict(request, provider, obj, code, events):
                    if (not events and request.method == "GET" and "/backupschedulers/" in request.url
                            and len(provider.writes) == after):
                        events.append(field)
                        obj[field] = bad
                    return obj, code

                with self.subTest(after=after, field=field):
                    result, provider, run, events = self.campaign(conflict)
                    self.assertEqual(events, [field])
                    self.assertFalse(result)
                    self.assertTrue(run.halted)
                    self.assertEqual(len(provider.writes), after)
                    self.assertEqual(run.pending, {"backupschedulers"})
                    self.assertNotIn("absence_confirmed", [e["event"] for e in provider.events])

    def test_ambiguous_writes_and_unproven_absence_have_no_replay(self):
        for method, expected in (("POST", 1), ("PUT", 2), ("DELETE", 3), ("missing", 3)):
            def uncertain(request, provider, obj, code, events):
                if request.method == method:
                    events.append(method)
                    raise requests.Timeout("uncertain transport")
                if method == "missing" and code == 404:
                    events.append(method)
                    obj = {"error": "permission denied"}
                return obj, code

            with self.subTest(method=method):
                result, provider, run, events = self.campaign(uncertain)
                self.assertEqual(events, [method])
                self.assertFalse(result)
                self.assertTrue(run.halted)
                self.assertEqual(len(provider.writes), expected)
                self.assertEqual(provider.events[-1]["manual_review_required"], ["backupschedulers"])
                self.assertNotIn("absence_confirmed", [e["event"] for e in provider.events])

    def test_acknowledged_identity_and_exact_inactive_body_are_mandatory(self):
        run = qa.runner_for("scheduler", AUTH, self.provider.emit)
        run.principal = run.owner = OWNER
        run.pending.add(run.kind)
        run.names[run.kind] = ["marker"]
        key = str(uuid.uuid4())
        run.owned[run.kind] = key
        bad_id = str(uuid.uuid4())
        cls = qa.resource.BackupScheduler
        for action, requested, data in (("delete", bad_id, None), ("create_definition", None, {}),
                                        ("update", key, dict(qa.SCHEDULER_FIELDS, name="marker", is_enabled=True)),
                                        ("update", key, dict(qa.SCHEDULER_FIELDS, name="marker", is_default=0)),
                                        ("update", key, dict(qa.SCHEDULER_FIELDS, name="wrong")),
                                        ("get", key, {}), ("delete_many", key, None)):
            with self.subTest(action=action), self.assertRaises(qa.Stop):
                path = f"backupschedulers/{requested}/" if requested else "backupschedulers/"
                run.call(cls, path, True, action=action, key=requested, data=data)
        self.assertFalse(self.provider.calls)

    def test_positive_receipt_orders_profile_ownership_inventory_and_absence(self):
        result, provider, run, _ = self.campaign()
        self.assertTrue(result)
        for index, (method, url) in enumerate(provider.calls):
            if method == "GET":
                continue
            self.assertEqual(provider.calls[index-2:index], [("GET", qa.BASE + "drives/?limit=1&offset=0")] * 2)
            self.assertTrue(url.startswith(qa.BASE + "backupschedulers/"))
        for _, _, body in provider.writes[:2]:
            self.assertEqual(body["type"], "snapshot")
            for field in ("is_enabled", "is_default", "enable_backup_policy_notifications",
                          "enable_retention_policy_notifications"):
                self.assertIs(body[field], False)
            self.assertEqual(body["manual_incremental_backup"], "")
            self.assertEqual(body["user_timezone"], "Etc/UTC")
            self.assertNotIn("remote_location", body)
            self.assertNotIn("drives", body)
        self.assertEqual(provider.writes[1][2]["name"], provider.writes[0][2]["name"] + "-updated")
        markers = [r["event"] for r in provider.events if r["event"] != "wire"]
        self.assertEqual(markers, ["profile_verified", "create_intent", "empty_inventory_verified",
                                   "acknowledged", "isolated", "rename_intent", "empty_inventory_verified",
                                   "rename_verified", "delete_intent", "empty_inventory_verified", "absence_confirmed", "summary"])
        self.assertEqual(provider.events[-2], {"event": "absence_confirmed", "kind": "backupschedulers",
                                              "direct": 404, "sdk": 404})
        self.assertFalse(run.pending)
        self.assertFalse(run.halted)


if __name__ == "__main__":
    unittest.main()
