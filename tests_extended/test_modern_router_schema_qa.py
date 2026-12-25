"""Strict modern router schema acceptance through the trusted live-runner path."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_next_extended", ROOT / "ci/run_next_extended.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


def documented(source):
    blocks = __import__("json").loads(
        (ROOT / "api_contract/sources" / f"{source}.json").read_text()
    )["blocks"]
    return next(block["schema"] for block in blocks if block.get("classification") == "schema-definition")


def current_schema():
    # Independent public-structure-derived fixture; deliberately not generated
    # from the implementation's MODERN_ROUTER_FIELDS acceptance table.
    field_rows = (
        ("applied_configuration_version", "integer", True, True, "str"),
        ("config_error", "dict", False, True, "str"),
        ("config_error_code", "string", False, True, "str"),
        ("config_pending_seconds", "integer", True, True, "str"),
        ("config_pending_since", "string", True, True, "str"),
        ("config_status", "string", True, True, "str"),
        ("configuration", "related", True, False, "str"),
        ("desired_configuration_version", "integer", True, True, "str"),
        ("jobs", "related", True, True, "str"),
        ("owner", "related", True, True, "NoneType"),
        ("package", "string", True, True, "str"),
        ("registration_status", "string", True, True, "str"),
        ("resource_uri", "string", True, True, "str"),
        ("state", "string", False, True, "NoneType"),
        ("status", "string", False, True, "str"),
        ("subscription_id", "integer", True, True, "str"),
        ("type", "string", True, False, "str"),
        ("uuid", "string", True, True, "NoneType"),
        ("workflow_revision", "integer", True, True, "str"),
    )
    fields = {name: {"type": kind, "required": required, "readonly": readonly,
                     "default": None if default_kind == "NoneType" else "No default provided.",
                     "help_text": ""}
              for name, kind, required, readonly, default_kind in field_rows}
    fields["configuration"]["fields"] = {}
    return {"allowed_list_http_methods": ["get", "put", "delete", "post"],
            "allowed_detail_http_methods": ["get", "put", "delete"],
            "default_format": "application/json", "default_limit": 20,
            "filtering": {key: "string rule" for key in ("name", "name__contains", "tag", "uuid")},
            "ordering": ["uuid", "name"], "fields": fields}


class ModernRouterSchemaTests(unittest.TestCase):
    def test_live_runner_selected_unconditionally_and_accepts_modern_schema(self):
        self.assertIs(runner.LiveRun, type(runner.runner_for("reads", ("u", "p"), lambda *_a, **_k: None)))
        self.assertIs(runner.Lifecycle, type(runner.runner_for("lifecycle", ("u", "p"), lambda *_a, **_k: None)))
        runner.modern_router_schema(current_schema())

    def test_live_runner_rejects_historical_snapshot(self):
        legacy = documented("virtualrouters")
        with self.assertRaises(runner.Stop):
            runner.modern_router_schema(legacy)
        self.assertEqual(set(legacy["fields"]), {"configuration", "jobs", "owner", "resource_uri", "runtime", "state", "status", "uuid", "type"})

    def test_actual_live_reads_count_mixed_audit_failure_and_modern_pass(self):
        modern = current_schema()
        events = []
        run = runner.LiveRun(("u", "p"), "reads", lambda event, **fields: events.append((event, fields)))
        responses = [(500, {"error": "server failure"}), (500, {"error": "server failure"}), (200, modern), (200, deepcopy(modern))]
        with patch.object(runner, "PLAN", (("logs/schema/", object, "get_schema", {}), ("virtual_routers/schema/", object, "get_schema", {}))), patch.object(run, "call", side_effect=responses):
            self.assertFalse(run.reads())
        summary = next(fields for event, fields in events if event == "summary")
        self.assertEqual((summary["passed"], summary["failed"], summary["skipped"], summary["calls"]), (1, 1, 0, 0))
        self.assertEqual([fields["result"] for event, fields in events if event == "pair"], ["paired_http_error", "paired_200"])

    def test_exact_contract_negative_matrix(self):
        mutations = []
        def changed(path, value):
            doc = current_schema()
            node = doc
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = value
            mutations.append(doc)
        changed(("unexpected",), True)
        missing = current_schema()
        del missing["ordering"]
        mutations.append(missing)
        changed(("ordering",), ["name", "uuid"])
        changed(("allowed_list_http_methods",), ["get"])
        changed(("allowed_list_http_methods",), ["get", "get", "post", "put"])
        changed(("allowed_detail_http_methods",), ["delete", "get", "put", "unknown"])
        changed(("allowed_detail_http_methods",), ["get", "post", "put"])
        changed(("default_format",), "text/plain")
        changed(("default_limit",), True)
        changed(("filtering", "name"), "")
        changed(("filtering", "extra"), "x")
        changed(("fields", "unknown"), {})
        changed(("fields", "uuid", "type"), "integer")
        changed(("fields", "uuid", "required"), 1)
        changed(("fields", "uuid", "readonly"), False)
        changed(("fields", "uuid", "help_text"), None)
        changed(("fields", "uuid", "default"), 7)
        changed(("fields", "configuration", "fields"), {"extra": {}})
        for document in mutations:
            with self.subTest(document=document), self.assertRaises(runner.Stop):
                runner.modern_router_schema(document)

    def test_method_order_permutations_and_empty_help_text_are_valid(self):
        doc = current_schema()
        doc["allowed_list_http_methods"] = ["post", "delete", "put", "get"]
        doc["allowed_detail_http_methods"] = ["delete", "get", "put"]
        doc["fields"]["uuid"]["help_text"] = ""
        runner.modern_router_schema(doc)

    def invoke_live_pair(self, left, right, statuses=(200, 200)):
        events = []
        run = runner.LiveRun(("u", "p"), "reads", lambda event, **fields: events.append((event, fields)))
        with patch.object(run, "call", side_effect=[(statuses[0], left), (statuses[1], right)]):
            result = run.read_pair("virtual_routers/schema/", object, "get_schema", {})
        return result, events

    def test_pair_value_mismatch_and_embedded_error_are_rejected(self):
        doc = current_schema()
        other = deepcopy(doc)
        other["ordering"] = ["name", "uuid"]
        with self.assertRaises(runner.Stop):
            self.invoke_live_pair(doc, other)
        error = {"error": "failed"}
        with self.assertRaises(runner.Stop):
            self.invoke_live_pair(error, error)

    def test_legacy_generic_checker_remains_available_for_historical_fixture(self):
        historical = documented("virtualrouters")
        with patch.object(runner, "decode", return_value={"blocks": [{"schema": historical}]}):
            runner.schema("virtual_routers/schema/", historical)


if __name__ == "__main__":
    unittest.main()
