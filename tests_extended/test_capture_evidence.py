"""Synthetic real-adapter coverage for extended response diagnostics."""
import io
import json
import unittest
from unittest.mock import patch

import requests
import urllib3
from cloudsigma import resource

from ci import run_next_extended as runner


class SyntheticAdapter(requests.adapters.HTTPAdapter):
    def __init__(self, status=404, body=b"", headers=None, error=None):
        super().__init__(max_retries=0)
        self.status = status
        self.body = body
        self.response_headers = headers or {"Content-Type": "application/json"}
        self.error = error

    def send(self, request, **kwargs):
        if self.error:
            raise self.error
        headers = dict(self.response_headers)
        headers.setdefault("Content-Length", str(len(self.body)))
        raw = urllib3.response.HTTPResponse(
            body=io.BytesIO(self.body), status=self.status, headers=headers,
            preload_content=False, decode_content=False,
            request_method=request.method,
        )
        reply = self.build_response(request, raw)
        reply._content = False
        return reply


class CaptureEvidenceTests(unittest.TestCase):
    def run_call(self, adapter, *, followup=False):
        events = []
        run = runner.Run(("synthetic", "synthetic"), "acl", lambda *a, **k: events.append((a, k)))
        run.owner = "synthetic-owner"
        run.principal = "synthetic-owner"
        run.expires = 4102444800
        run.authorization_end = 4102444800
        run.owned = {"acls": "00000000-0000-4000-8000-000000000001"}
        run.names = {"acls": ["name", "name-updated"]}
        session_factory = runner.Guard
        original_get_adapter = requests.Session.get_adapter

        def adapter_for(session, url):
            if isinstance(session, session_factory):
                return adapter
            return original_get_adapter(session, url)

        with patch.object(requests.Session, "get_adapter", adapter_for):
            key = run.owned["acls"]
            rejected = (adapter.error is not None or adapter.status != 404
                        or adapter.body != b'{"error_type":"notexist"}')
            if rejected:
                with self.assertRaises(runner.Stop):
                    run.call(resource.Acls, "acls/" + key + "/", False, action="get", key=key)
                self.assertTrue(run.halted)
            else:
                run.call(resource.Acls, "acls/" + key + "/", False, action="get", key=key)
            if followup:
                if rejected:
                    with self.assertRaises(runner.Stop):
                        run.call(resource.Acls, "acls/" + key + "/", True,
                                 action="update", key=key,
                                 data={"meta": {}, "grantees": [], "rules": [],
                                       "tags": [], "name": "name-updated"})
                else:
                    run.call(resource.Acls, "acls/" + key + "/", True,
                             action="update", key=key,
                             data={"meta": {}, "grantees": [], "rules": [],
                                   "tags": [], "name": "name-updated"})
        return run, events

    def test_empty_html_404_emits_rejected_and_not_absence(self):
        run, events = self.run_call(SyntheticAdapter(404, b"", {"Content-Type": "text/html"}))
        rejected = [fields for args, fields in events if args == ("capture_rejected",)]
        self.assertEqual(rejected, [{"stage": "empty_body", "status": 404,
                                     "kind": "acls", "method": "GET", "sdk": False}])
        self.assertTrue(any(args == ("no_response",) for args, _ in events))
        self.assertTrue(run.halted)

    def test_mixed_error_and_invalid_json_rejected(self):
        for body, stage in ((b'{"error_type":"notexist","other":{"error_type":"denied"}}', "absence_shape"),
                            (b"{", "json_parse")):
            with self.subTest(stage=stage):
                _, events = self.run_call(SyntheticAdapter(404, body))
                rejected = [fields for args, fields in events if args == ("capture_rejected",)]
                self.assertEqual(rejected[0]["stage"], stage)
                self.assertEqual(rejected[0]["status"], 404)

    def test_invalid_utf8_and_framing_rejected(self):
        cases = ((b"\xff", {"Content-Type": "application/json"}, "utf8"),
                 (b"{}", {"Content-Type": "application/json", "Content-Length": "3"}, "framing"))
        for body, headers, stage in cases:
            with self.subTest(stage=stage):
                _, events = self.run_call(SyntheticAdapter(404, body, headers))
                rejected = [fields for args, fields in events if args == ("capture_rejected",)]
                self.assertEqual(rejected[0]["stage"], stage)

    def test_transport_failure_has_null_status_and_no_false_absence(self):
        run, events = self.run_call(SyntheticAdapter(error=requests.ConnectionError("private")), followup=True)
        rejected = [fields for args, fields in events if args == ("capture_rejected",)]
        self.assertEqual(rejected[0], {"stage": "transport", "status": None,
                                       "kind": "acls", "method": "GET", "sdk": False})
        self.assertTrue(any(args == ("no_response",) for args, _ in events))
        self.assertTrue(run.halted)
        self.assertEqual(run.calls, 1)

    def test_valid_absence_and_status_are_actual(self):
        run, events = self.run_call(SyntheticAdapter(404, b'{"error_type":"notexist"}'))
        self.assertTrue(any(args == ("wire",) and fields.get("status") == 404
                            for args, fields in events))
        self.assertFalse(any(args == ("capture_rejected",) for args, _ in events))
        self.assertEqual(run.owned["acls"], "00000000-0000-4000-8000-000000000001")

    def test_valid_control_leaves_no_transport_failure_state(self):
        run, events = self.run_call(SyntheticAdapter(404, b'{"error_type":"notexist"}'))
        self.assertFalse(run.halted)
        self.assertTrue(any(args == ("wire",) for args, _ in events))

    def test_receipt_never_contains_response_or_exception_data(self):
        _, events = self.run_call(SyntheticAdapter(404, b"sensitive-body", {
            "Content-Type": "text/private-type", "X-Request-ID": "private-id"}))
        serialized = json.dumps(events)
        for secret in ("sensitive-body", "private-type", "private-id", "private"):
            self.assertNotIn(secret, serialized)

    def lifecycle_adapter(self, fail_method=None):
        calls = []
        key = "00000000-0000-4000-8000-000000000001"
        record = {"uuid": key, "resource_uri": "/api/2.0/acls/" + key + "/",
                  "name": "name", "owner": {"uuid": "00000000-0000-4000-8000-000000000002"},
                  "meta": {}, "grantees": [], "rules": [], "tags": []}

        class Adapter(requests.adapters.HTTPAdapter):
            def send(self, request, **kwargs):
                calls.append((request.method, request.url))
                if request.method == fail_method:
                    raise requests.ConnectionError("synthetic transport loss")
                status = {"POST": 201, "GET": 200, "PUT": 200, "DELETE": 204}[request.method]
                payload = {"objects": [record]} if request.method == "POST" else record
                raw = urllib3.response.HTTPResponse(
                    body=io.BytesIO(b"" if status == 204 else json.dumps(payload).encode()),
                    status=status, headers={"Content-Type": "application/json"},
                    preload_content=False, request_method=request.method,
                )
                reply = self.build_response(request, raw)
                reply._content = False
                return reply

        return Adapter(), calls, key

    def test_lost_direct_get_after_post_halts_before_cleanup_delete(self):
        adapter, calls, key = self.lifecycle_adapter("GET")
        events = []
        run = runner.Lifecycle(("synthetic", "synthetic"), "acl", lambda *a, **k: events.append((a, k)))
        run.principal = run.owner = "00000000-0000-4000-8000-000000000002"
        run.expires = 4102444800
        run.authorization_end = 4102444800
        run.names["acls"] = ["name"]
        run.pending.add("acls")
        original = requests.Session.get_adapter

        def adapter_for(session, url):
            return adapter if isinstance(session, runner.Guard) else original(session, url)

        with patch.object(requests.Session, "get_adapter", adapter_for):
            code, obj = run.call(resource.Acls, "acls/", True, action="create",
                                 data={"meta": {}, "grantees": [], "rules": [], "tags": [], "name": "name"})
            self.assertEqual(code, 201)
            run.owned["acls"] = key
            with self.assertRaises(runner.Stop):
                run.call(resource.Acls, "acls/" + key + "/", False, key=key)
        self.assertEqual([method for method, _ in calls], ["POST", "GET"])
        self.assertTrue(run.halted)
        self.assertIn("acls", run.pending)
        self.assertEqual(sum(method == "DELETE" for method, _ in calls), 0)
        self.assertTrue(any(args == ("capture_rejected",) for args, _ in events))
        self.assertTrue(any(args == ("no_response",) for args, _ in events))

    def test_lost_sdk_put_after_post_halts_without_delete_and_valid_control(self):
        adapter, calls, key = self.lifecycle_adapter("PUT")
        run = runner.Lifecycle(("synthetic", "synthetic"), "acl", lambda *a, **k: None)
        run.principal = run.owner = "00000000-0000-4000-8000-000000000002"
        run.expires = 4102444800
        run.authorization_end = 4102444800
        run.names["acls"] = ["name", "name-updated"]
        run.pending.add("acls")
        original = requests.Session.get_adapter

        def adapter_for(session, url):
            return adapter if isinstance(session, runner.Guard) else original(session, url)

        with patch.object(requests.Session, "get_adapter", adapter_for):
            code, _ = run.call(resource.Acls, "acls/", True, action="create",
                               data={"meta": {}, "grantees": [], "rules": [], "tags": [], "name": "name"})
            self.assertEqual(code, 201)
            run.owned["acls"] = key
            with self.assertRaises(runner.Stop):
                run.call(resource.Acls, "acls/" + key + "/", True, action="update", key=key,
                         data={"meta": {}, "grantees": [], "rules": [], "tags": [], "name": "name-updated"})
        self.assertEqual([method for method, _ in calls], ["POST", "PUT"])
        self.assertTrue(run.halted)
        self.assertIn("acls", run.pending)

        valid, valid_calls, valid_key = self.lifecycle_adapter()
        control = runner.Lifecycle(("synthetic", "synthetic"), "acl", lambda *a, **k: None)
        control.principal = control.owner = "00000000-0000-4000-8000-000000000002"
        control.expires = 4102444800
        control.authorization_end = 4102444800
        control.names["acls"] = ["name"]
        control.pending.add("acls")
        with patch.object(requests.Session, "get_adapter", lambda session, url: valid if isinstance(session, runner.Guard) else original(session, url)):
            code, _ = control.call(resource.Acls, "acls/", True, action="create",
                                   data={"meta": {}, "grantees": [], "rules": [], "tags": [], "name": "name"})
            self.assertEqual(code, 201)
            control.owned["acls"] = valid_key
            code, obj = control.call(resource.Acls, "acls/" + valid_key + "/", False, key=valid_key)
            self.assertEqual(code, 200)
            self.assertEqual(obj["uuid"], valid_key)
        self.assertEqual([method for method, _ in valid_calls], ["POST", "GET"])


if __name__ == "__main__":
    unittest.main()
