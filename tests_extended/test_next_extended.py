"""Network-denied tests at the installed SDK's requests adapter boundary."""

import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import uuid

import requests
from urllib3.response import HTTPResponse
from ci import run_next_extended as qa

AUTH = ("fixture-user", "fixture-secret")
OWNER = str(uuid.uuid4())
PRIVATE = "never-log-this-value"
EPOCH = str(int(time.time()))
CONTEXT = dict(
    GITHUB_ACTOR="rjcloudsigma",
    GITHUB_ACTOR_ID="8023624",
    GITHUB_TRIGGERING_ACTOR="rjcloudsigma",
    NEXT_AUTHORIZED_AT=EPOCH,
    NEXT_DISPATCH_EPOCH=EPOCH,
    CLOUDSIGMA_QA_ACCOUNT_UUID=OWNER,
    GITHUB_REPOSITORY=qa.REPO,
    GITHUB_REF=qa.MASTER,
    GITHUB_WORKFLOW_REF=f"{qa.REPO}/.github/workflows/next-extended.yml@{qa.MASTER}",
    GITHUB_EVENT_NAME="workflow_dispatch",
    GITHUB_RUN_ATTEMPT="1",
    NEXT_ACK="true",
    NEXT_SCENARIO="snapshot",
)


def documented(source):
    root = Path(qa.__file__).resolve().parents[1]
    blocks = json.loads(
        (root / "api_contract" / "sources" / f"{source}.json").read_text()
    )["blocks"]
    return next(
        b["schema"] for b in blocks if b.get("classification") == "schema-definition"
    )


class Provider:
    def __init__(self):
        self.calls = []
        self.db = {}
        self.keys = {}
        self.events = []
        self.writes = []
        self.transform = lambda k, m, data, wire: data
        self.alter = lambda k, m, payload, code: (payload, code)

    def emit(self, event, **fields):
        self.events.append(dict(event=event, **fields))

    def send(self, request, **kwargs):
        url = urlsplit(request.url)
        parts = url.path.removeprefix("/api/2.0/").strip("/").split("/")
        kind = parts[0]
        method = request.method
        self.calls.append((method, request.url))
        code = 200
        if method != "GET":
            data = json.loads(request.body) if request.body else None
            self.writes.append((kind, method, data))
        if method == "POST":
            obj = dict(data if kind == "snapshots" else data["objects"][0])
            key = self.keys[kind] = str(uuid.uuid4())
            obj.update(uuid=key, grantees=[], tags=[], owner={"uuid": OWNER})
            if kind == "drives":
                obj.update(status="unmounted", mounted_on=[], snapshots=[])
            elif kind == "snapshots":
                obj.update(status="available", drive={"uuid": obj["drive"]})
                self.db["drives"]["snapshots"] = [{"uuid": key}]
            else:
                obj.update(status="stopped", runtime=None, pubkeys=[])
            self.db[kind] = obj
            reply, code = {"objects": [obj]}, 201
        elif method == "PUT":
            self.db[kind].update(data)
            reply = self.db[kind]
        elif method == "DELETE":
            del self.db[kind]
            if kind == "snapshots":
                self.db["drives"]["snapshots"] = []
            reply, code = None, 204
        elif kind == "profile":
            reply = {"uuid": OWNER, "email": PRIVATE}
        elif parts[-1] == "schema":
            reply = documented("audit_logs" if kind == "logs" else "virtualrouters")
        elif parts[-1] == "packages":
            reply = {
                "meta": {"total_count": 1},
                "objects": [{"subscriptions": [PRIVATE]}],
            }
        elif len(parts) == 1:
            offset = int(parse_qs(url.query).get("offset", ["0"])[0])
            reply = {
                "meta": {
                    "offset": offset,
                    "limit": 1,
                    "next": "https://elsewhere.invalid/",
                },
                "objects": [] if offset else [{"name": PRIVATE}],
            }
        elif kind in self.db:
            reply = self.db[kind]
        else:
            reply, code = (
                [dict(error_type="notexist", error_message=PRIVATE, error_point=None)],
                404,
            )
        reply, code = self.alter(kind, method, json.loads(json.dumps(reply)), code)
        wire = requests.Response()
        wire.url, wire.request, wire.status_code = request.url, request, code
        wire.headers["Content-Type"] = "application/json; charset=utf-8"
        data = b"" if code == 204 else json.dumps(reply).encode()
        data = self.transform(kind, method, data, wire)
        wire.raw = HTTPResponse(body=io.BytesIO(data), preload_content=False)
        return wire


class Extended(unittest.TestCase):
    def setUp(self):
        self.fake = Provider()
        transport = patch.object(
            requests.adapters.HTTPAdapter, "send", side_effect=self.fake.send
        )
        delay = patch.object(qa.time, "sleep")
        transport.start()
        delay.start()
        self.addCleanup(transport.stop)
        self.addCleanup(delay.stop)

    def run_mode(self, mode):
        self.run_obj = (qa.Run if mode == "reads" else qa.Lifecycle)(
            AUTH, mode, self.fake.emit
        )
        env = dict(CONTEXT, NEXT_SCENARIO=mode)
        env.update(getattr(self, "overrides", {}))
        with patch.dict(os.environ, env, clear=True):
            ok = self.run_obj.reads() if mode == "reads" else self.run_obj.lifecycle()
        receipt = json.dumps(self.fake.events)
        for private in (*AUTH, PRIVATE, OWNER, *self.fake.keys.values()):
            self.assertNotIn(private, receipt)
        self.assertLessEqual(len(self.fake.calls), qa.LIMIT)
        self.assertTrue(all(url.startswith(qa.BASE) for _, url in self.fake.calls))
        self.assertEqual(
            len(self.fake.writes), len({(k, m) for k, m, _ in self.fake.writes})
        )
        return ok

    def test_schedule_and_manual_selection(self):
        self.assertEqual(qa.selection(CONTEXT), "snapshot")
        self.assertEqual(qa.selection(dict(CONTEXT, NEXT_SCENARIO="server")), "server")
        self.assertEqual(
            qa.selection(
                dict(
                    CONTEXT,
                    GITHUB_EVENT_NAME="schedule",
                    NEXT_SCENARIO="reads",
                    NEXT_ACK="false",
                )
            ),
            "reads",
        )
        for key, value in [
            ("GITHUB_REF", "refs/tags/master"),
            ("GITHUB_REPOSITORY", "elsewhere/fork"),
            ("GITHUB_WORKFLOW_REF", "wrong"),
            ("GITHUB_EVENT_NAME", "pull_request_target"),
            ("GITHUB_EVENT_NAME", "schedule"),
            ("NEXT_ACK", "false"),
            ("NEXT_SCENARIO", "snapshot,server"),
            ("GITHUB_RUN_ATTEMPT", "2"),
        ]:
            with self.subTest(key=key, value=value), self.assertRaises(qa.Stop):
                qa.selection(dict(CONTEXT, **{key: value}))

    def test_workflow_privilege_boundary(self):
        workflow = (
            Path(qa.__file__).resolve().parents[1]
            / ".github/workflows/next-extended.yml"
        ).read_text()
        self.assertEqual(
            set(re.findall(r"secrets\.(\w+)", workflow)),
            {"NEXT_QA_USERNAME", "NEXT_QA_PASSWORD", "NEXT_QA_ACCOUNT_UUID"},
        )
        for token in (
            "group: next-qa-account",
            "github.actor == 'rjcloudsigma'",
            "github.actor_id == '8023624'",
            "github.triggering_actor == 'rjcloudsigma'",
            "github.run_attempt == '1'",
            "NEXT_DISPATCH_EPOCH: ${{ steps.dispatch.outputs.epoch }}",
            "NEXT_AUTHORIZED_AT: ${{ inputs.authorized_at }}",
            "CLOUDSIGMA_QA_ACCOUNT_UUID:",
            "queue: max",
            "cancel-in-progress: false",
            "contents: read",
            "environment: next-qa",
            "persist-credentials: false",
            "default: reads",
            "default: false",
            "refs/heads/master",
            "ci/requirements-3.12.lock",
            "github.event_name == 'schedule' && 'reads'",
            "python -I -B ci/run_next_extended.py",
        ):
            self.assertIn(token, workflow)
        self.assertNotRegex(workflow, r"pull_request|push:|: write|continue-on-error")
        pins = re.findall(r"uses: .*@(.*)", workflow)
        self.assertEqual(len(pins), 3)
        for pin in pins:
            self.assertRegex(pin, r"^[a-f0-9]{40}$")

    def test_read_pairs_and_offsets_do_not_follow_links(self):
        self.assertTrue(self.run_mode("reads"))
        self.assertEqual(len(self.fake.calls), 28)
        self.assertEqual(self.fake.calls[::2], self.fake.calls[1::2])
        self.assertFalse(self.fake.writes)
        self.assertEqual(
            sum(url.endswith("?limit=1&offset=1") for _, url in self.fake.calls), 10
        )
        self.assertFalse(
            any("/detail/" in u or u.endswith("/logs/") for _, u in self.fake.calls)
        )
        self.assertEqual(self.fake.events[-1]["passed"], 14)

    def test_persistent_schema_error_is_not_recovery(self):
        self.fake.alter = lambda k, m, v, c: (PRIVATE, 500) if k == "logs" else (v, c)
        self.assertFalse(self.run_mode("reads"))
        self.assertEqual(
            self.fake.events[5],
            dict(
                event="pair",
                route="logs/schema/",
                result="paired_http_error",
                direct=500,
                sdk=500,
            ),
        )
        self.assertEqual(self.fake.events[-1]["failed"], 1)

    def test_schema_divergence(self):
        self.fake.alter = lambda k, m, v, c: (
            (PRIVATE, 500) if k == "logs" and len(self.fake.calls) % 2 else (v, c)
        )
        self.assertFalse(self.run_mode("reads"))
        self.assertEqual(self.fake.events[5]["result"], "divergence")

    def test_offset_must_be_honoured(self):
        def malformed(k, m, v, c):
            if k == "drives":
                v["meta"]["offset"] = 0
            return v, c

        self.fake.alter = malformed
        self.assertFalse(self.run_mode("reads"))
        self.assertGreater(self.fake.events[-1]["skipped"], 0)

    def test_sdk_decode_is_checked_against_wire(self):
        with patch.object(
            qa.resource.Profile,
            "get",
            autospec=True,
            side_effect=self.corrupt(qa.resource.Profile.get),
        ):
            self.assertFalse(self.run_mode("reads"))
        self.assertEqual(len(self.fake.calls), 2)

    @staticmethod
    def corrupt(original):
        def changed(obj):
            original(obj)
            return {"uuid": OWNER}

        return changed

    def test_rate_limit_stops_before_write(self):
        self.fake.alter = lambda k, m, v, c: (PRIVATE, 429)
        self.assertFalse(self.run_mode("server"))
        self.assertEqual(len(self.fake.calls), 1)
        self.assertFalse(self.fake.writes)

    def test_redirect_stops_before_second_read(self):
        self.fake.alter = lambda k, m, v, c: (PRIVATE, 302)
        self.assertFalse(self.run_mode("reads"))
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.fake.events[-1]["skipped"], 13)

    def test_full_server_definition_no_boot_and_password_not_logged(self):
        self.assertTrue(self.run_mode("server"))
        self.assertEqual(
            [(k, m) for k, m, d in self.fake.writes],
            [("servers", m) for m in ("POST", "PUT", "DELETE")],
        )
        data = self.fake.writes[1][2]
        self.assertEqual(
            set(data), {"name", "mem", "cpu", "smp", "vnc_password", "drives", "nics"}
        )
        self.assertEqual(
            (data["mem"], data["cpu"], data["smp"], data["drives"], data["nics"]),
            (2**29, 1000, 1, [], []),
        )
        self.assertEqual(len(data["vnc_password"]), 24)
        self.assertNotIn(data["vnc_password"], json.dumps(self.fake.events))
        self.assertNotIn("?", self.fake.calls[-3][1])
        self.assertEqual(self.fake.calls[-2:], [("GET", self.fake.calls[-3][1])] * 2)
        self.assertFalse(self.fake.db)

    def test_snapshot_bare_body_child_first_and_paired_absence(self):
        self.assertTrue(self.run_mode("snapshot"))
        self.assertEqual(
            [(k, m) for k, m, d in self.fake.writes],
            [
                ("drives", "POST"),
                ("snapshots", "POST"),
                ("snapshots", "PUT"),
                ("snapshots", "DELETE"),
                ("drives", "DELETE"),
            ],
        )
        body = self.fake.writes[1][2]
        self.assertEqual(set(body), {"drive", "meta", "name"})
        self.assertEqual(body["drive"], self.fake.keys["drives"])
        self.assertEqual(
            [r["kind"] for r in self.fake.events if r["event"] == "absence_confirmed"],
            ["snapshots", "drives"],
        )
        for i, (method, url) in enumerate(self.fake.calls):
            if method == "DELETE":
                self.assertEqual(self.fake.calls[i + 1 : i + 3], [("GET", url)] * 2)
                self.assertEqual(self.fake.calls[i - 2 : i], [("GET", url)] * 2)
        self.assertFalse(self.fake.db)

    def test_ambiguous_snapshot_holds_parent(self):
        def lost(k, m, v, c):
            if k == "snapshots" and m == "POST":
                raise requests.Timeout(PRIVATE)
            return v, c

        self.fake.alter = lost
        self.assertFalse(self.run_mode("snapshot"))
        self.assertEqual([m for _, m, _ in self.fake.writes], ["POST", "POST"])
        self.assertEqual(
            self.fake.events[-1]["manual_review_required"], ["drives", "snapshots"]
        )

    def test_malformed_ack_no_adoption(self):
        def bad(k, m, v, c):
            if m == "POST":
                v["objects"][0]["uuid"] = "not-an-id"
            return v, c

        self.fake.alter = bad
        self.assertFalse(self.run_mode("server"))
        self.assertEqual(len(self.fake.writes), 1)
        self.assertEqual(self.fake.events[-1]["manual_review_required"], ["servers"])

    def test_wrong_parent_blocks_all_followup_mutations(self):
        def drift(k, m, v, c):
            if k == "snapshots" and m == "GET":
                v["drive"]["uuid"] = str(uuid.uuid4())
            return v, c

        self.fake.alter = drift
        self.assertFalse(self.run_mode("snapshot"))
        self.assertEqual(len(self.fake.writes), 2)

    def test_detachment_rechecked_before_snapshot(self):
        def attach(k, m, v, c):
            if k == "drives" and m == "GET" and len(self.fake.calls) == 6:
                v["mounted_on"] = [{}]
            return v, c

        self.fake.alter = attach
        self.assertFalse(self.run_mode("snapshot"))
        self.assertEqual(len(self.fake.writes), 1)

    def test_parent_drift_before_child_delete_holds_both(self):
        def foreign(k, m, v, c):
            if (
                k == "drives"
                and m == "GET"
                and any(a == "PUT" for _, a, _ in self.fake.writes)
            ):
                v["snapshots"].append({"uuid": str(uuid.uuid4())})
            return v, c

        self.fake.alter = foreign
        self.assertFalse(self.run_mode("snapshot"))
        self.assertNotIn("DELETE", [m for _, m, _ in self.fake.writes])
        self.assertEqual(self.fake.events[-1]["cleanup_errors"], ["snapshots"])

    def test_server_rechecks_isolation_and_owner_even_on_cleanup(self):
        for key, value in [
            ("owner", {"uuid": str(uuid.uuid4())}),
            ("nics", [{}]),
            ("drives", [{}]),
            ("status", "running"),
            ("runtime", {}),
            ("name", "elsewhere"),
            ("tags", [{}]),
            ("grantees", [{}]),
            ("smp", True),
            ("uuid", str(uuid.uuid4())),
        ]:
            with self.subTest(key=key):
                self.fake.calls.clear()
                self.fake.writes.clear()

                def drift(k, m, v, c):
                    if k == "servers" and m == "GET" and len(self.fake.calls) == 6:
                        v[key] = value
                    return v, c

                self.fake.alter = drift
                self.assertFalse(self.run_mode("server"))
                self.assertEqual(len(self.fake.writes), 1)

    def test_lost_put_fails_but_revalidates_for_cleanup(self):
        def lost(k, m, v, c):
            if m == "PUT":
                raise requests.Timeout(PRIVATE)
            return v, c

        self.fake.alter = lost
        self.assertFalse(self.run_mode("server"))
        self.assertFalse(self.fake.db)
        self.assertEqual(self.fake.events[-1]["manual_review_required"], [])

    def test_lost_delete_can_prove_absence_but_not_success(self):
        def lost(k, m, v, c):
            if m == "DELETE" and k == "snapshots":
                raise requests.Timeout(PRIVATE)
            return v, c

        self.fake.alter = lost
        self.assertFalse(self.run_mode("snapshot"))
        self.assertEqual(self.fake.events[-1]["cleanup_errors"], ["snapshots"])
        self.assertEqual(self.fake.events[-1]["manual_review_required"], [])
        self.assertFalse(self.fake.db)

    def test_one_404_not_enough_for_parent_cleanup(self):
        def partial(k, m, v, c):
            if k == "snapshots" and c == 404 and self.fake.calls[-2][0] == "GET":
                return PRIVATE, 500
            return v, c

        self.fake.alter = partial
        self.assertFalse(self.run_mode("snapshot"))
        self.assertIn("drives", self.fake.db)
        self.assertEqual(
            self.fake.events[-1]["manual_review_required"], ["drives", "snapshots"]
        )

    def test_visibility_poll_bounded_even_during_cleanup(self):
        self.fake.alter = lambda k, m, v, c: (
            (dict(error_type="notexist", error_message=PRIVATE, error_point=None), 404)
            if k == "servers" and m == "GET"
            else (v, c)
        )
        self.assertFalse(self.run_mode("server"))
        self.assertEqual(len(self.fake.calls), 3 + 4 * qa.POLL_PAIRS)
        self.assertEqual(len(self.fake.writes), 1)

    def test_deadline_and_cancel_reserve_only_cleanup(self):
        run = qa.Lifecycle(AUTH, "server", self.fake.emit)
        with (
            patch.object(qa.time, "monotonic", return_value=run.start + 180),
            self.assertRaises(qa.Stop),
        ):
            run.before_send("servers", "POST")
        run.cancelled = True
        with self.assertRaises(qa.Stop):
            run.before_send("servers", "POST")
        run.cleaning = True
        with (
            patch.object(qa.time, "monotonic", return_value=run.start + 480),
            self.assertRaises(qa.Stop),
        ):
            run.before_send("servers", "DELETE")
        run.calls = qa.LIMIT
        with self.assertRaises(qa.Stop):
            run.before_send("servers", "DELETE")

    def test_main_persists_prewrite_and_redacted_recovery_receipts(self):
        env = dict(
            CONTEXT,
            NEXT_SCENARIO="server",
            CLOUDSIGMA_QA_USERNAME=AUTH[0],
            CLOUDSIGMA_QA_PASSWORD=AUTH[1],
            CLOUDSIGMA_QA_ENDPOINT="https://elsewhere.invalid/",
            CLOUDSIGMA_QA_SERVER_ID=OWNER,
        )
        with (
            tempfile.TemporaryDirectory() as path,
            patch.dict(os.environ, env, clear=True),
            patch.object(qa.sys, "argv", ["run_next_extended.py"]),
            patch.object(qa.signal, "signal"),
            patch.object(qa.sys, "stdout", new_callable=io.StringIO) as log,
        ):
            receipt = Path(path) / "next-extended.jsonl"

            def check(k, m, v, c):
                if m == "POST":
                    self.intent_on_disk = "create_intent" in receipt.read_text()
                if m == "PUT":
                    raise requests.Timeout(PRIVATE)
                return v, c

            self.fake.alter = check
            old = os.getcwd()
            try:
                os.chdir(path)
                self.assertEqual(qa.main(), 1)
            finally:
                os.chdir(old)
            self.assertTrue(self.intent_on_disk)
            output = receipt.read_text()
            self.assertEqual(log.getvalue(), output)
            self.assertIn(
                hashlib.sha256(self.fake.keys["servers"].encode()).hexdigest(), output
            )
            for value in (
                *AUTH,
                OWNER,
                PRIVATE,
                self.fake.keys["servers"],
                self.fake.writes[1][2]["vnc_password"],
            ):
                self.assertNotIn(value, output)
            self.assertTrue(all(url.startswith(qa.BASE) for _, url in self.fake.calls))

    def test_short_acknowledgements_use_paired_readback_not_defaults(self):
        def minimal(k, m, v, c):
            if m == "POST":
                obj = v["objects"][0]
                v = {"objects": [{"name": obj["name"], "uuid": obj["uuid"]}]}
            if m == "PUT":
                v = {"name": v["name"], "uuid": v["uuid"]}
            return v, c

        self.fake.alter = minimal
        for mode in ("server", "snapshot"):
            with self.subTest(mode=mode):
                self.fake.writes.clear()
                self.assertTrue(self.run_mode(mode))
                self.assertFalse(self.fake.db)
        acks = [
            i for i, r in enumerate(self.fake.events) if r["event"] == "acknowledged"
        ]
        self.assertEqual(len(acks), 3)
        for i in acks:
            ack = self.fake.events[i]
            self.assertEqual(
                ack["fingerprint"],
                hashlib.sha256(self.fake.keys[ack["kind"]].encode()).hexdigest(),
            )
            self.assertEqual(
                [r["method"] for r in self.fake.events[i + 1 : i + 3]], ["GET", "GET"]
            )

    def test_ack_owner_conflict_sticky_but_fingerprint_preserved(self):
        def conflict(k, m, v, c):
            if m == "POST":
                v["objects"][0]["owner"] = {"uuid": str(uuid.uuid4())}
            return v, c

        self.fake.alter = conflict
        self.assertFalse(self.run_mode("server"))
        self.assertEqual(len(self.fake.calls), 3)
        self.assertEqual(len(self.fake.writes), 1)
        self.assertIn("acknowledged", [r["event"] for r in self.fake.events])
        self.assertEqual(self.fake.events[-1]["manual_review_required"], ["servers"])

    def test_missing_readback_evidence_never_authorizes_mutation(self):
        for kind, fields in [
            ("servers", ("pubkeys", "grantees", "tags", "owner", "runtime", "nics")),
            ("drives", ("snapshots", "owner", "mounted_on")),
            ("snapshots", ("owner", "drive", "tags")),
        ]:
            for field in fields:
                with self.subTest(kind=kind, field=field):
                    self.fake.calls.clear()
                    self.fake.writes.clear()
                    self.fake.db.clear()

                    def missing(k, m, v, c):
                        if k == kind and m == "GET":
                            del v[field]
                        return v, c

                    self.fake.alter = missing
                    self.assertFalse(
                        self.run_mode("server" if kind == "servers" else "snapshot")
                    )
                    self.assertTrue(all(m == "POST" for _, m, _ in self.fake.writes))
                    self.assertIn(kind, self.fake.events[-1]["manual_review_required"])

    def test_profile_identity_disagreement_blocks_create(self):
        def mismatch(k, m, v, c):
            if k == "profile" and len(self.fake.calls) == 2:
                v["uuid"] = str(uuid.uuid4())
            return v, c

        self.fake.alter = mismatch
        self.assertFalse(self.run_mode("snapshot"))
        self.assertEqual(self.fake.calls, [("GET", qa.BASE + "profile/")] * 2)

    def test_no_schema_recovery_for_200_error_envelope(self):
        self.fake.alter = lambda k, m, v, c: (
            ({"error": PRIVATE}, 200) if k == "logs" else (v, c)
        )
        self.assertFalse(self.run_mode("reads"))
        self.assertEqual(self.fake.events[5]["result"], "check_failed")

    def test_guard_blocks_unexpected_destination_or_mutated_body(self):
        run = qa.Lifecycle(AUTH, "server", self.fake.emit)
        target = qa.BASE + "servers/"
        for url, body in [("https://elsewhere.invalid/", {}), (target, {"nics": [{}]})]:
            with (
                self.subTest(url=url),
                qa.Guard(run, target, "POST", {}, "servers") as guard,
            ):
                with self.assertRaises(qa.Stop):
                    guard.post(
                        url,
                        auth=AUTH,
                        json=body,
                        allow_redirects=False,
                        timeout=qa.TIMEOUT,
                    )
        self.assertFalse(self.fake.calls)

    def test_read_only_transport_rejects_writes(self):
        run = qa.Run(AUTH, "reads", self.fake.emit)
        with self.assertRaises(qa.Stop):
            run.call(
                qa.resource.Server, "servers/", True, action="create", data={"nics": []}
            )
        self.assertFalse(self.fake.calls)

    def test_config_must_be_disabled(self):
        with (
            patch.object(qa.sys, "argv", ["run_next_extended.py"]),
            patch.object(qa.conf, "config", {"client": PRIVATE}),
            self.assertRaises(qa.Stop),
        ):
            qa.main()
        self.assertFalse(self.fake.calls)

    def test_graceful_cancel_after_ack_runs_cleanup_only(self):
        def cancel(k, m, v, c):
            if m == "POST":
                self.run_obj.cancelled = True
            return v, c

        self.fake.alter = cancel
        self.assertFalse(self.run_mode("server"))
        self.assertEqual([m for _, m, _ in self.fake.writes], ["POST", "DELETE"])
        self.assertFalse(self.fake.db)

    def test_wrong_create_marker_not_acknowledged(self):
        def wrong(k, m, v, c):
            if m == "POST":
                v["objects"][0]["name"] = "foreign"
            return v, c

        self.fake.alter = wrong
        self.assertFalse(self.run_mode("server"))
        self.assertNotIn("acknowledged", [r["event"] for r in self.fake.events])
        self.assertEqual(len(self.fake.calls), 3)

    def test_lagging_parent_waits_for_only_known_child_then_empty(self):
        lag = {"after_create": 1, "after_delete": 1}

        def eventual(k, m, v, c):
            if (
                k == "drives"
                and m == "GET"
                and c == 200
                and "snapshots" in self.fake.keys
            ):
                child = self.fake.keys["snapshots"]
                if "snapshots" in self.fake.db and lag["after_create"]:
                    v["snapshots"] = []
                    lag["after_create"] -= 1
                elif "snapshots" not in self.fake.db and lag["after_delete"]:
                    v["snapshots"] = [child]
                    lag["after_delete"] -= 1
            return v, c

        self.fake.alter = eventual
        self.assertTrue(self.run_mode("snapshot"))
        self.assertEqual(sum(lag.values()), 0)
        self.assertFalse(self.fake.db)

    def test_unresolved_retired_child_never_deletes_disk(self):
        def stale(k, m, v, c):
            if (
                k == "drives"
                and m == "GET"
                and "snapshots" in self.fake.keys
                and "snapshots" not in self.fake.db
            ):
                v["snapshots"] = [self.fake.keys["snapshots"]]
            return v, c

        self.fake.alter = stale
        self.assertFalse(self.run_mode("snapshot"))
        self.assertEqual(self.fake.events[-1]["manual_review_required"], ["drives"])
        self.assertEqual(
            [k for k, m, _ in self.fake.writes if m == "DELETE"], ["snapshots"]
        )

    def test_no_retry_after_policy_stop_during_cleanup(self):
        def denied(k, m, v, c):
            if (
                k == "servers"
                and m == "GET"
                and any(a == "PUT" for _, a, _ in self.fake.writes)
            ):
                return PRIVATE, 403
            return v, c

        self.fake.alter = denied
        self.assertFalse(self.run_mode("server"))
        self.assertEqual([m for _, m, _ in self.fake.writes], ["POST", "PUT"])
        self.assertEqual(self.fake.events[-1]["manual_review_required"], ["servers"])
        self.assertEqual(sum(r.get("status") == 403 for r in self.fake.events), 1)

    def test_cancel_before_child_transport_does_not_orphan_disk(self):
        original = self.fake.emit

        def cancel(event, **fields):
            original(event, **fields)
            if event == "create_intent" and fields["kind"] == "snapshots":
                self.run_obj.cancelled = True

        self.fake.emit = cancel
        self.assertFalse(self.run_mode("snapshot"))
        self.assertIn("create_not_sent", [r["event"] for r in self.fake.events])
        self.assertEqual(
            [(k, m) for k, m, _ in self.fake.writes],
            [("drives", "POST"), ("drives", "DELETE")],
        )
        self.assertFalse(self.fake.db)

    def conflict(self, mode, target, change, expected):
        # Alter one reply only. A subsequent clean GET must not erase a conflict.
        self.fake.__init__()
        seen = []

        def inject(kind, method, body, response):
            if len(self.fake.calls) == target:
                seen.append((kind, method))
                return change(body)
            return body

        self.fake.transform = inject
        self.assertFalse(self.run_mode(mode))
        self.assertTrue(seen)
        self.assertTrue(self.run_obj.halted)
        self.assertEqual([m for _, m, _ in self.fake.writes], expected)
        self.assertTrue(self.fake.events[-1]["manual_review_required"])
        self.assertEqual(len(self.fake.calls), target)

    def test_duplicate_owner_and_nics_on_ack_readback_and_cleanup(self):
        for target, writes in ((3, 1), (4, 1), (5, 1), (8, 2), (11, 2), (12, 2)):
            for field, replacement in (
                (b'"owner":', b'"owner":{},"owner":'),
                (b'"nics":', b'"nics":[{}],"nics":'),
            ):
                with self.subTest(target=target, field=field):
                    self.conflict(
                        "server",
                        target,
                        lambda b: b.replace(field, replacement),
                        ["POST", "PUT"][:writes],
                    )

    def test_invalid_encoding_duplicate_escape_and_nonfinite_are_sticky(self):
        for member in (
            b'"extra":"\xff"',
            b'"extra":NaN',
            b'"extra":Infinity',
            b'"extra":-Infinity',
            b'"extra":1e999',
            b'"\\u006eics":[{}]',
            b'"extra":{"x":1,"x":1}',
        ):
            for target in (4, 5):
                with self.subTest(member=member, target=target):
                    self.conflict(
                        "server",
                        target,
                        lambda b: b"{" + member + b"," + b[1:],
                        ["POST"],
                    )

    def test_typed_singleton_no_siblings_direct_sdk_and_cleanup(self):
        variants = [
            lambda row: {"objects": row},
            lambda row: {"objects": [row], "owner": {}},
            lambda row: {"objects": [row], "errors": []},
            lambda row: {"objects": [row], "uuid": row["uuid"]},
            lambda row: [row],
            lambda row: {"objects": [row, row]},
            lambda row: {"objects": [{"objects": [row]}]},
            lambda row: {"objects": [False]},
            lambda row: dict(row, error=PRIVATE),
            lambda row: dict(row, errors=[PRIVATE]),
        ]
        for variant in variants:
            for target in (3, 4, 5, 8, 11, 12):

                def change(data):
                    raw = json.loads(data)
                    row = raw["objects"][0] if "objects" in raw else raw
                    return json.dumps(variant(row)).encode()

                with self.subTest(target=target, variant=variants.index(variant)):
                    self.conflict(
                        "server",
                        target,
                        change,
                        ["POST"] if target < 8 else ["POST", "PUT"],
                    )

    def test_snapshot_duplicate_drive_on_wire_stops_child_and_disk(self):
        for target in (8, 9, 10, 15, 20, 21):
            with self.subTest(target=target):
                self.conflict(
                    "snapshot",
                    target,
                    lambda b: b.replace(b'"drive":', b'"drive":{},"drive":'),
                    ["POST", "POST"] + (["PUT"] if target >= 15 else []),
                )

    def test_foreign_nested_child_links_on_parent_readbacks(self):
        for field in ("owner", "drive", "parent", "resource_uri", "name"):
            for target in (11, 12, 18, 19):

                def change(data):
                    raw = json.loads(data)
                    raw["snapshots"][0][field] = (
                        {"uuid": str(uuid.uuid4())}
                        if field not in ("resource_uri", "name")
                        else PRIVATE
                    )
                    return json.dumps(raw).encode()

                with self.subTest(field=field, target=target):
                    self.conflict(
                        "snapshot",
                        target,
                        change,
                        ["POST", "POST"] + (["PUT"] if target >= 18 else []),
                    )

    def test_conflicting_ref_uri_and_nested_association(self):
        for field in ("owner", "drive"):
            for extra in ("resource_uri", "owner", "drive", "parent"):

                def change(data):
                    raw = json.loads(data)
                    raw[field][extra] = PRIVATE
                    return json.dumps(raw).encode()

                with self.subTest(field=field, extra=extra):
                    self.conflict("snapshot", 10, change, ["POST", "POST"])

    def test_supported_singleton_wrapping_and_reference_links(self):
        def valid(k, m, obj, code):
            if m == "POST":
                obj = obj["objects"][0]
            if code != 200 or k == "profile":
                return obj, code
            obj["resource_uri"] = f"/api/2.0/{k}/{obj['uuid']}/"
            obj["owner"]["resource_uri"] = f"/api/2.0/user/{OWNER}/"
            if k == "drives" and obj["snapshots"]:
                child = obj["snapshots"][0]
                child.update(
                    owner={"uuid": OWNER},
                    drive={"uuid": obj["uuid"]},
                    resource_uri=f"/api/2.0/snapshots/{child['uuid']}/",
                )
            return {"objects": [obj]}, code

        self.fake.alter = valid
        self.assertTrue(self.run_mode("snapshot"))
        self.assertFalse(self.fake.db)

    def test_sticky_sdk_value_mismatch_including_detail_and_update(self):
        for method in ("get", "update"):
            self.fake.__init__()
            original = getattr(qa.resource.Server, method)

            def mismatch(obj, *args, **kwargs):
                row = original(obj, *args, **kwargs)
                return dict(row, smp=True)  # compares equal to 1 in Python

            with (
                self.subTest(method=method),
                patch.object(
                    qa.resource.Server, method, autospec=True, side_effect=mismatch
                ),
            ):
                self.assertFalse(self.run_mode("server"))
                self.assertTrue(self.run_obj.halted)
                self.assertNotIn("DELETE", [m for _, m, _ in self.fake.writes])
                self.assertEqual(
                    self.fake.events[-1]["manual_review_required"], ["servers"]
                )

    def test_snapshot_delete_body_or_false_absence_cannot_release_disk(self):
        for target in (22, 23, 24):
            with self.subTest(target=target):
                self.conflict(
                    "snapshot",
                    target,
                    lambda _: b'{"objects": [{}]}',
                    ["POST", "POST", "PUT", "DELETE"],
                )

    def test_invalid_profile_either_wire_never_creates(self):
        for target in (1, 2):
            self.fake.__init__()
            self.fake.transform = lambda k, m, b, w: (
                b.replace(b'"uuid":', b'"uuid":null,"uuid":')
                if len(self.fake.calls) == target
                else b
            )
            with self.subTest(target=target):
                self.assertFalse(self.run_mode("server"))
                self.assertFalse(self.fake.writes)

    def test_pin_is_independent_of_two_matching_profiles(self):
        for pin in ("", PRIVATE, str(uuid.UUID(int=0)), str(uuid.uuid4())):
            self.fake.__init__()
            self.overrides = {"CLOUDSIGMA_QA_ACCOUNT_UUID": pin}
            with self.subTest(pin_type=len(pin)):
                self.assertFalse(self.run_mode("snapshot"))
                self.assertFalse(self.fake.writes)
                self.assertNotIn(
                    "profile_verified", [e["event"] for e in self.fake.events]
                )
                if pin:
                    self.assertNotIn(pin, json.dumps(self.fake.events))
        self.assertEqual(len(self.fake.calls), 2)

    def test_actor_trigger_attempt_and_queue_age_before_credentials(self):
        now = int(EPOCH)
        for extra in (
            {"GITHUB_ACTOR": "different"},
            {"GITHUB_ACTOR_ID": "8023625"},
            {"GITHUB_TRIGGERING_ACTOR": "different"},
            {"GITHUB_RUN_ATTEMPT": "2"},
            {"NEXT_AUTHORIZED_AT": ""},
            {"NEXT_DISPATCH_EPOCH": ""},
            {"NEXT_AUTHORIZED_AT": str(now - 61)},
            {"NEXT_AUTHORIZED_AT": str(now + 1)},
            {"NEXT_DISPATCH_EPOCH": str(now + 1)},
            {
                "NEXT_AUTHORIZED_AT": str(now - 300),
                "NEXT_DISPATCH_EPOCH": str(now - 299),
            },
            {"NEXT_AUTHORIZED_AT": str(now - 1), "NEXT_DISPATCH_EPOCH": str(now - 300)},
        ):
            with (
                self.subTest(keys=list(extra)),
                patch.object(qa.time, "time", return_value=now),
            ):
                with self.assertRaises(qa.Stop):
                    qa.selection(dict(CONTEXT, **extra))
                self.overrides = extra
                self.assertFalse(self.run_mode("server"))
                self.assertFalse(self.fake.calls)

    def test_expiry_after_profile_or_creation_preserves_only_safe_cleanup(self):
        for target in (2, 3):
            self.fake.__init__()
            now = int(EPOCH)

            def advance(k, m, row, code):
                nonlocal now
                if len(self.fake.calls) == target:
                    now += qa.APPROVAL_SECONDS
                return row, code

            self.fake.alter = advance
            with (
                self.subTest(target=target),
                patch.object(qa.time, "time", side_effect=lambda: now),
            ):
                self.assertFalse(self.run_mode("server"))
                self.assertEqual(
                    [m for _, m, _ in self.fake.writes],
                    [] if target == 2 else ["POST", "DELETE"],
                )
                self.assertFalse(self.fake.db)

    def test_documented_schemas_and_honest_scheduled_failure(self):
        audit = documented("audit_logs")
        router = documented("virtualrouters")
        self.assertEqual(audit["allowed_list_http_methods"], ["get"])
        self.assertEqual(audit["allowed_detail_http_methods"], [])
        self.assertEqual(
            router["allowed_list_http_methods"], ["get", "put", "delete", "post"]
        )
        self.assertEqual(
            router["allowed_detail_http_methods"], ["get", "put", "delete"]
        )
        self.assertEqual(len(audit["fields"]), 10)
        self.assertEqual(len(router["fields"]), 9)
        self.overrides = {
            "GITHUB_EVENT_NAME": "schedule",
            "NEXT_ACK": "false",
            "CLOUDSIGMA_QA_ACCOUNT_UUID": "",
        }
        self.fake.alter = lambda k, m, v, c: (
            ({"error": PRIVATE}, 500) if k == "logs" else (v, c)
        )
        self.assertFalse(self.run_mode("reads"))
        self.assertEqual(len(self.fake.calls), 28)
        self.assertFalse(self.fake.writes)
        self.assertEqual(self.fake.events[-1]["passed"], 13)
        self.assertEqual(self.fake.events[-1]["failed"], 1)
        self.assertEqual(self.fake.events[-2]["result"], "paired_200")

    def test_both_schemas_reject_fake_errors_methods_and_descriptors(self):
        for kind in ("logs", "virtual_routers"):
            for mutate in (
                lambda v: v.update(error=PRIVATE),
                lambda v: v.update(errors=[]),
                lambda v: v.update(error=PRIVATE, fields={"value": False}),
                lambda v: v.pop("allowed_list_http_methods"),
                lambda v: v.pop("allowed_detail_http_methods"),
                lambda v: v.update(allowed_list_http_methods="get"),
                lambda v: v["allowed_detail_http_methods"].append("post"),
                lambda v: v["allowed_list_http_methods"].append("get"),
                lambda v: v["fields"].update(uuid=False),
                lambda v: v["fields"]["uuid"].update(type="fake"),
                lambda v: v["fields"]["uuid"].update(readonly=1),
                lambda v: v["fields"]["uuid"].pop("required"),
                lambda v: v["fields"]["uuid"].update(help_text=[]),
                lambda v: v["fields"].pop("uuid"),
            ):
                self.fake.__init__()

                def invalid(k, m, v, c):
                    if k == kind and "fields" in v:
                        mutate(v)
                    return v, c

                self.fake.alter = invalid
                with self.subTest(kind=kind, mutation=mutate.__code__.co_firstlineno):
                    self.assertFalse(self.run_mode("reads"))
                    self.assertFalse(self.fake.writes)
                    self.assertEqual(self.fake.events[-1]["failed"], 1)
                    self.assertEqual(len(self.fake.calls), 4 if kind == "logs" else 28)

    def test_nested_router_field_and_schema_value_mismatch(self):
        for nested in (False, True):
            self.fake.__init__()

            def malformed(k, m, v, c):
                if k == "virtual_routers" and "fields" in v:
                    if nested:
                        v["fields"]["runtime"]["fields"]["stats"] = None
                    elif len(self.fake.calls) == 28:
                        v["fields"]["uuid"]["help_text"] += "!"
                return v, c

            self.fake.alter = malformed
            self.assertFalse(self.run_mode("reads"))
            self.assertEqual(self.fake.events[-2]["result"], "check_failed")
            self.assertFalse(self.fake.writes)

    def test_collection_success_with_error_is_not_a_pass(self):
        for target in (5, 6, 25, 26):
            for nested in (False, True):
                self.fake.__init__()

                def invalid(k, m, v, c):
                    if len(self.fake.calls) == target:
                        (v["objects"][0] if nested else v)["error"] = PRIVATE
                    return v, c

                self.fake.alter = invalid
                with self.subTest(target=target, nested=nested):
                    self.assertFalse(self.run_mode("reads"))
                    self.assertFalse(self.fake.writes)

    def test_streamed_size_bound_before_decoding_for_all_statuses(self):
        for status in (200, 302, 404, 500):
            for declared in (False, True):
                reads = []

                class Body:
                    def read(self, amount, *, decode_content):
                        reads.append((amount, decode_content))
                        return b" " * min(amount, qa.MAX_BYTES + 1)

                    def close(self):
                        pass

                def deliver(request, **options):
                    wire = requests.Response()
                    wire.status_code = status
                    wire.headers["Location"] = "https://elsewhere.invalid/"
                    if declared:
                        wire.headers["Content-Length"] = str(qa.MAX_BYTES + 1)
                    wire.raw = Body()
                    return wire

                with (
                    self.subTest(status=status, declared=declared),
                    patch.object(
                        requests.adapters.HTTPAdapter, "send", side_effect=deliver
                    ) as send,
                ):
                    self.assertFalse(self.run_mode("reads"))
                    self.assertEqual(send.call_count, 1)
                    self.assertTrue(send.call_args.kwargs["stream"])
                    self.assertEqual(
                        reads, [] if declared else [(qa.MAX_BYTES + 1, False)]
                    )
                    self.assertFalse(self.fake.writes)

    def test_encoded_invalid_or_incomplete_length_halts_before_cleanup(self):
        for headers in (
            {"Content-Encoding": "gzip"},
            {"Content-Length": "1"},
            {"Content-Length": "-1"},
            {"Content-Length": "12", "Transfer-Encoding": "chunked"},
        ):
            self.fake.__init__()

            def alter(k, m, b, w):
                if len(self.fake.calls) == 5:
                    w.headers.update(headers)
                return b

            self.fake.transform = alter
            self.assertFalse(self.run_mode("server"))
            self.assertTrue(self.run_obj.halted)
            self.assertEqual(len(self.fake.writes), 1)

    def test_wall_clock_trickle_interrupts_before_socket_inactivity(self):
        import threading

        previous = qa.signal.getsignal(qa.signal.SIGALRM)
        started = time.monotonic()

        def stall(k, m, b, w):
            threading.Event().wait(2)
            return b

        self.fake.transform = stall
        with patch.object(qa, "REQUEST_SECONDS", 0.05):
            self.assertFalse(self.run_mode("reads"))
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(qa.signal.getsignal(qa.signal.SIGALRM), previous)
        self.assertEqual(qa.signal.getitimer(qa.signal.ITIMER_REAL), (0, 0))

    def test_phase_deadline_clips_request_and_cleanup_remains_bounded(self):
        current = 99.0

        def late_reply(k, m, b, w):
            nonlocal current
            current += 0.2
            return b

        self.fake.transform = late_reply
        for cleaning, limit in ((False, 180), (True, 480)):
            with (
                self.subTest(cleaning=cleaning),
                patch.object(qa.time, "monotonic", side_effect=lambda: current),
                patch.object(
                    qa.signal, "setitimer", wraps=qa.signal.setitimer
                ) as timer,
            ):
                run = qa.Run(AUTH, "reads", self.fake.emit)
                run.cleaning = cleaning
                current += limit - 0.1
                with self.assertRaises(qa.Stop):
                    run.call(qa.resource.Profile, "profile/", True)
                self.assertAlmostEqual(timer.call_args_list[0].args[1], 0.1)
                with self.assertRaises(qa.Stop):
                    run.before_send("profile", "GET")

    def test_installed_sdk_guard_auth_headers_timeout_and_no_redirection(self):
        self.assertIn("site-packages", Path(qa.resource.__file__).resolve().parts)
        original = qa.Guard.send
        for change in (
            "Authorization",
            "Cookie",
            "Host",
            "Accept-Encoding",
            "timeout",
            "verify",
            "allow_redirects",
            "proxies",
            "url",
            "method",
            "body",
        ):
            self.fake.__init__()

            def mutate(guard, request, **options):
                if len(self.fake.calls) == 1:
                    if change in ("timeout", "verify", "allow_redirects", "proxies"):
                        options[change] = PRIVATE
                    elif change in ("url", "method", "body"):
                        setattr(request, change, "{}")
                    else:
                        request.headers[change] = PRIVATE
                return original(guard, request, **options)

            with self.subTest(change=change), patch.object(qa.Guard, "send", mutate):
                self.assertFalse(self.run_mode("server"))
                self.assertEqual(len(self.fake.calls), 1)
                self.assertFalse(self.fake.writes)

    def test_dispatch_verified_from_bounded_original_run_only(self):
        env = dict(CONTEXT, GH_TOKEN=PRIVATE, GITHUB_RUN_ID="123", GITHUB_SHA="a" * 40)
        env.pop("NEXT_DISPATCH_EPOCH")
        operator = dict(login="rjcloudsigma", id=8023624)
        created = qa.datetime.fromtimestamp(int(EPOCH), qa.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        row = dict(
            id=123,
            run_attempt=1,
            head_branch="master",
            head_sha=env["GITHUB_SHA"],
            event="workflow_dispatch",
            path=".github/workflows/next-extended.yml",
            actor=operator,
            triggering_actor=operator,
            created_at=created,
        )
        for change in (
            {},
            {"actor": dict(operator, id=1)},
            {"triggering_actor": dict(operator, id=1)},
            {"triggering_actor": dict(operator, login="other")},
            {"id": 321},
            {"run_attempt": 2},
            {"run_attempt": True},
            {"event": "push"},
            {"head_sha": "b" * 40},
            {"head_branch": "other"},
            {"path": "other"},
            {"created_at": "2020-01-01T00:00:00Z"},
        ):
            with (
                self.subTest(fields=list(change)),
                patch.object(qa.http.client, "HTTPSConnection") as connect,
            ):
                conn = connect.return_value
                reply = conn.getresponse.return_value
                reply.status = 200
                reply.headers = {}
                reply.read.return_value = json.dumps(dict(row, **change)).encode()
                if change:
                    with self.assertRaises(qa.Stop):
                        qa.dispatch(env)
                else:
                    self.assertEqual(qa.dispatch(env), EPOCH)
                connect.assert_called_once_with("api.github.com", timeout=10)
                self.assertEqual(
                    conn.request.call_args.args,
                    ("GET", "/repos/cloudsigma/pycloudsigma/actions/runs/123"),
                )
                reply.read.assert_called_once_with(qa.MAX_BYTES + 1)
                conn.close.assert_called_once()
        self.assertFalse(self.fake.calls)

    def test_metadata_redirect_size_or_duplicate_actor_fails_closed(self):
        env = dict(CONTEXT, GH_TOKEN=PRIVATE, GITHUB_RUN_ID="123", GITHUB_SHA="a" * 40)
        for code, raw in (
            (302, b""),
            (200, b" " * (qa.MAX_BYTES + 1)),
            (200, b'{"actor":1,"actor":2}'),
        ):
            with (
                self.subTest(status=code),
                patch.object(qa.http.client, "HTTPSConnection") as connect,
            ):
                conn = connect.return_value
                reply = conn.getresponse.return_value
                reply.status = code
                reply.headers = {}
                reply.read.return_value = raw
                with self.assertRaises(qa.Stop):
                    qa.dispatch(env)
                if code == 302:
                    reply.read.assert_not_called()
                conn.close.assert_called_once()

    def test_unambiguous_wire_hint_on_sdk_create_mismatch_never_grants_custody(self):
        original = qa.resource.Server.create

        def corrupt(obj, *args, **kwargs):
            return dict(original(obj, *args, **kwargs), cpu=999)

        with patch.object(
            qa.resource.Server, "create", autospec=True, side_effect=corrupt
        ):
            self.assertFalse(self.run_mode("server"))
        self.assertEqual(len(self.fake.writes), 1)
        self.assertFalse(self.run_obj.owned)
        (hint,) = [
            e for e in self.fake.events if e["event"] == "unconfirmed_fingerprint"
        ]
        self.assertEqual(
            hint["fingerprint"],
            hashlib.sha256(self.fake.keys["servers"].encode()).hexdigest(),
        )
        self.assertEqual(self.fake.events[-1]["manual_review_required"], ["servers"])

    def test_profile_and_reads_do_not_require_a_mutation_authorization(self):
        env = dict(
            CONTEXT,
            NEXT_SCENARIO="reads",
            NEXT_ACK="false",
            GITHUB_EVENT_NAME="schedule",
        )
        for key in (
            "GITHUB_ACTOR",
            "GITHUB_ACTOR_ID",
            "GITHUB_TRIGGERING_ACTOR",
            "NEXT_DISPATCH_EPOCH",
            "NEXT_AUTHORIZED_AT",
            "CLOUDSIGMA_QA_ACCOUNT_UUID",
        ):
            env.pop(key)
        self.assertEqual(qa.selection(env), "reads")
        with patch.dict(os.environ, env, clear=True):
            self.assertTrue(qa.Run(AUTH, "reads", self.fake.emit).reads())
        self.assertEqual(len(self.fake.calls), 28)
        self.assertFalse(self.fake.writes)

    def test_conflicting_absence_documents_hold_parent(self):
        for data in (
            b'[{"uuid":"other"}]',
            b'{"error":{"owner":{}}}',
            b'{"success":true}',
            b'{"error":1,"error":2}',
            b'{"error":NaN}',
        ):
            for target in (23, 24):
                with self.subTest(target=target):
                    self.conflict(
                        "snapshot",
                        target,
                        lambda _: data,
                        ["POST", "POST", "PUT", "DELETE"],
                    )

    def test_write_requires_verified_identity_even_without_entrypoint(self):
        run = qa.Lifecycle(AUTH, "snapshot", self.fake.emit)
        for cleaning, method in ((False, "POST"), (True, "DELETE")):
            run.cleaning = cleaning
            with self.assertRaises(qa.Stop):
                run.before_send("drives", method)
        self.assertFalse(run.writes)
        self.assertFalse(self.fake.calls)

    def test_explicit_http_mutation_error_is_not_lost_transport(self):
        for target in (15, 22):
            self.fake.__init__()

            def failure(k, m, v, c):
                return (
                    ({"error": PRIVATE}, 500)
                    if len(self.fake.calls) == target
                    else (v, c)
                )

            self.fake.alter = failure
            self.assertFalse(self.run_mode("snapshot"))
            self.assertTrue(self.run_obj.halted)
            self.assertEqual(len(self.fake.calls), target)
            self.assertEqual(
                self.fake.events[-1]["manual_review_required"], ["drives", "snapshots"]
            )

    def test_pinned_single_create_envelopes_with_synthetic_custody(self):
        sources = Path(qa.__file__).resolve().parents[1] / "api_contract" / "sources"
        seen = []

        def replay(kind, method, reply, code):
            if method != "POST":
                return reply, code
            blocks = json.loads((sources / f"{kind}.json").read_text())["blocks"]
            (raw,) = [
                b["fixture_payload"]
                for b in blocks
                if b.get("anchor") == "creating"
                and b.get("status_code") == 201
                and len(b["fixture_payload"]["objects"]) == 1
            ]
            row = raw["objects"][0]
            synthetic = reply["objects"][0]
            for field in ("uuid", "name", "cpu", "mem", "smp", "size", "vnc_password"):
                if field in synthetic:
                    row[field] = synthetic[field]
            row["resource_uri"] = f"/api/2.0/{kind}/{row['uuid']}/"
            row["owner"].update(uuid=OWNER, resource_uri=f"/api/2.0/user/{OWNER}/")
            if kind == "snapshots":
                parent = synthetic["drive"]["uuid"]
                row["drive"].update(
                    uuid=parent, resource_uri=f"/api/2.0/drives/{parent}/"
                )
            seen.append(kind)
            return raw, code

        self.fake.alter = replay
        for scenario in ("server", "snapshot"):
            self.assertTrue(self.run_mode(scenario))
            self.assertFalse(self.fake.db)
        self.assertEqual(seen, ["servers", "drives", "snapshots"])

    def test_unexpected_prepared_update_blocks_later_delete(self):
        original = qa.Guard.send

        def mutate(guard, request, **options):
            if request.method == "PUT":
                request.body = '{"name":"unexpected"}'
            return original(guard, request, **options)

        with patch.object(qa.Guard, "send", mutate):
            self.assertFalse(self.run_mode("server"))
        self.assertTrue(self.run_obj.halted)
        self.assertEqual([m for _, m, _ in self.fake.writes], ["POST"])
        self.assertEqual(self.fake.events[-1]["manual_review_required"], ["servers"])
