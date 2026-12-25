"""Synthetic wire regressions; reuse providers, not their test cases or rosters."""

import json
import unittest
from unittest.mock import patch

import test_next_extended as extended
import test_router_fixture as fixture


NOTEXIST = dict(error_type="notexist", error_message=extended.PRIVATE, error_point=None)
FAILURES = (
    {"error_type": "permission"},
    {"error_point": None},
    {" ERROR_TYPE ": "backend"},
    {" Error_Point ": "field"},
    {"unsupported": True},
    {"SUPPORTED ": False},
    {" Success": False},
    {"status": "  FaIlEd \t"},
    {" STATUS ": " UNSUPPORTED "},
)


def sides(first):
    return ((first,), (first + 1,), (first, first + 1))


class ExtendedEvidence(unittest.TestCase):
    setUp = extended.Extended.setUp
    run_mode = extended.Extended.run_mode

    def reject_absence(self, mode, first, body):
        kind = {14: "servers", 23: "snapshots", 28: "drives"}[first]
        pending = ["drives", "snapshots"] if first == 23 else [kind]
        for targets in sides(first):
            with self.subTest(kind=kind, targets=targets):
                self.fake.__init__()
                self.fake.transform = lambda k, m, data, wire: (
                    body if len(self.fake.calls) in targets else data
                )
                self.assertFalse(self.run_mode(mode))
                self.assertTrue(self.run_obj.halted)
                self.assertEqual(len(self.fake.calls), targets[0])
                self.assertEqual(sorted(self.run_obj.owned), pending)
                self.assertEqual(
                    self.fake.events[-1]["manual_review_required"], pending
                )
                self.assertEqual(self.fake.events[-1]["cleanup_errors"], [kind])
                self.assertFalse(
                    any(
                        e["event"] == "absence_confirmed" and e["kind"] == kind
                        for e in self.fake.events
                    )
                )
                if kind == "snapshots":
                    self.assertIsNone(self.run_obj.retired)
                    self.assertIn("drives", self.fake.db)
                    self.assertIn({"event": "parent_retained"}, self.fake.events)
                    self.assertEqual(
                        [k for k, m, _ in self.fake.writes if m == "DELETE"], [kind]
                    )

    def test_permission_backend_and_unknown_never_release_custody(self):
        for mode, first in (("server", 14), ("snapshot", 23), ("snapshot", 28)):
            for category in ("permission", "backend", "unknown"):
                self.reject_absence(
                    mode,
                    first,
                    json.dumps(dict(NOTEXIST, error_type=category)).encode(),
                )

    def test_nested_ambiguous_absence_keeps_child_and_disk(self):
        other = dict(NOTEXIST, error_type="permission")
        for value in (
            [NOTEXIST, other],
            {"errors": [other]},
            {"error": other},
            dict(NOTEXIST, extra={"errors": [other]}),
            dict(NOTEXIST, error_point=other),
            dict(NOTEXIST, error_message=[other]),
            dict(NOTEXIST, **{" ERROR_TYPE ": "backend"}),
            {"error": "Not Found", "details": other},
            {"error": "backend"},
            {"error": extended.PRIVATE},
            {"error_point": None},
            {"error_type": None},
            {"error_type": "NOTEXIST "},
            {"status": 404},
            None,
            False,
            [],
            {},
            "missing",
        ):
            self.reject_absence("snapshot", 23, json.dumps(value).encode())

    def test_empty_404_never_proves_absence(self):
        for mode, first in (("server", 14), ("snapshot", 23), ("snapshot", 28)):
            self.reject_absence(mode, first, b"")

    def test_status_alone_at_call_boundary_cannot_release_custody(self):
        qa = extended.qa
        original = qa.Run.call
        for target in (23, 24):
            self.fake.__init__()

            def drop_proof(run, *args, **kwargs):
                code, value = original(run, *args, **kwargs)
                return code, None if run.calls == target else value

            with patch.object(qa.Run, "call", drop_proof):
                self.assertFalse(self.run_mode("snapshot"))
            self.assertEqual(len(self.fake.calls), target)
            self.assertTrue(self.run_obj.halted)
            self.assertEqual(sorted(self.run_obj.owned), ["drives", "snapshots"])
            self.assertIn("drives", self.fake.db)

    def test_mixed_present_and_absent_pair_is_sticky(self):
        for target in (23, 24):
            self.fake.__init__()
            seen = []

            def disagree(k, m, value, code):
                if k == "snapshots" and m == "GET" and code == 200:
                    seen.append(value)
                if len(self.fake.calls) == target:
                    return seen[-1], 200
                return value, code

            self.fake.alter = disagree
            self.assertFalse(self.run_mode("snapshot"))
            self.assertTrue(self.run_obj.halted)
            self.assertEqual(len(self.fake.calls), 24)
            self.assertEqual(sorted(self.run_obj.owned), ["drives", "snapshots"])
            self.assertIn("drives", self.fake.db)

    def test_conflicting_predelete_error_blocks_cleanup_attempts(self):
        for target in (11, 12, 20, 21):
            self.fake.__init__()

            def denied(k, m, value, code):
                if len(self.fake.calls) == target:
                    return [dict(NOTEXIST, error_type="permission")], 404
                return value, code

            self.fake.alter = denied
            self.assertFalse(self.run_mode("server" if target < 20 else "snapshot"))
            self.assertTrue(self.run_obj.halted)
            self.assertEqual(len(self.fake.calls), target)
            self.assertFalse(any(m == "DELETE" for _, m, _ in self.fake.writes))
            self.assertTrue(self.fake.events[-1]["manual_review_required"])

    def test_both_wires_must_independently_establish_absence(self):
        for shape in (
            NOTEXIST,
            [NOTEXIST],
            {"errors": [NOTEXIST]},
            {"error": NOTEXIST},
            {"error": "Not found."},
            {"error_type": "notexist"},
        ):
            self.fake.__init__()

            def evidence(k, m, value, code):
                if code == 404:
                    value = shape if len(self.fake.calls) % 2 else [NOTEXIST]
                return value, code

            self.fake.alter = evidence
            self.assertTrue(self.run_mode("snapshot"))
            self.assertEqual(len(self.fake.calls), 29)
            self.assertEqual(
                [
                    e["kind"]
                    for e in self.fake.events
                    if e["event"] == "absence_confirmed"
                ],
                ["snapshots", "drives"],
            )

    def reject_read(self, first, mutate):
        for targets in sides(first):
            with self.subTest(targets=targets):
                self.fake.__init__()

                def corrupt(k, m, value, code):
                    if len(self.fake.calls) in targets:
                        mutate(value)
                    return value, code

                self.fake.alter = corrupt
                self.assertFalse(self.run_mode("reads"))
                self.assertFalse(self.fake.writes)
                self.assertEqual(len(self.fake.calls), first + 1)
                self.assertEqual(self.fake.events[-1]["failed"], 1)
                self.assertEqual(self.fake.events[-1]["passed"], (first - 1) // 2)

    def test_filter_maps_require_reviewed_structure_not_error_records(self):
        for first in (3, 27):
            for bad in (
                {"error_type": "backend"},
                {},
                {"uuid": []},
                {"error_point": "uuid"},
            ):
                self.reject_read(first, lambda v: v.update(filtering=bad))
            for bad in (None, [], {}, "  ", {"errors": [NOTEXIST]}):
                self.reject_read(first, lambda v: v["filtering"].update(uuid=bad))

    def test_descriptor_defaults_do_not_hide_nested_errors(self):
        for first in (3, 27):
            for bad in (
                {"error_type": "permission"},
                [NOTEXIST],
                {},
                {"field": [NOTEXIST]},
            ):
                self.reject_read(
                    first, lambda v: v["fields"]["uuid"].update(default=bad)
                )
        for bad in (
            {"error_point": None},
            {"nested": {"errors": [NOTEXIST]}},
            [NOTEXIST],
        ):
            self.reject_read(
                27,
                lambda v: v["fields"]["runtime"]["fields"]["stats"].update(default=bad),
            )

    def test_pinned_nested_and_mutable_scalar_defaults_are_valid(self):
        def change(k, m, v, c):
            if "fields" in v:
                v["fields"]["uuid"]["default"] = "synthetic"
                v["fields"]["uuid"]["help_text"] = "Location-specific"
                if k == "virtual_routers":
                    self.assertEqual(
                        v["fields"]["runtime"]["fields"]["stats"]["default"], {}
                    )
            return v, c

        self.fake.alter = change
        self.assertTrue(self.run_mode("reads"))
        self.assertEqual(self.fake.events[-1]["passed"], 14)
        self.assertFalse(self.fake.writes)

    def test_router_summary_and_packages_reject_failure_flags(self):
        for first in (21, 25):
            for bad in FAILURES:
                self.reject_read(first, lambda v: v["objects"][0].update(bad))
            self.reject_read(first, lambda v: v["meta"].update(error_point=None))
            self.reject_read(
                first,
                lambda v: v["objects"][0].update(
                    details=[{"error_type": "permission"}]
                ),
            )

    def test_pagination_and_result_flags_are_typed_not_feature_data(self):
        for meta in (
            {"limit": True},
            {"limit": 2},
            {"total_count": False},
            {"total_count": 0},
        ):
            self.reject_read(21, lambda v: v["meta"].update(meta))
        self.fake.__init__()

        def legitimate(k, m, value, code):
            if k == "virtual_routers" and value.get("objects"):
                value["objects"][0].update(
                    unsupported=False, features={"ha": {"supported": False}}
                )
            return value, code

        self.fake.alter = legitimate
        self.assertTrue(self.run_mode("reads"))
        self.assertEqual(self.fake.events[-1]["passed"], 14)

    def test_paired_audit_500_still_fails_read_only(self):
        self.fake.alter = lambda k, m, v, c: (
            ([dict(NOTEXIST, error_type="backend")], 500) if k == "logs" else (v, c)
        )
        self.assertFalse(self.run_mode("reads"))
        self.assertEqual(len(self.fake.calls), 28)
        self.assertFalse(self.fake.writes)
        self.assertEqual(self.fake.events[5]["result"], "paired_http_error")
        self.assertEqual(self.fake.events[-1]["passed"], 13)
        self.assertEqual(self.fake.events[-1]["failed"], 1)


class RouterEvidence(unittest.TestCase):
    setUp = fixture.FixtureTests.setUp
    send = fixture.FixtureTests.send
    stopped = fixture.FixtureTests.stopped
    reject_pair = fixture.FixtureTests.reject_pair

    def test_partial_ipsec_rows_and_ambiguous_envelopes(self):
        for suffix in ("ipsec/status/", "ipsec/capabilities/"):
            for marker in FAILURES:
                self.reject_pair(suffix, {"objects": [marker]})
            self.reject_pair(
                suffix, {"objects": [{"supported": True}], "error_point": None}
            )
            self.reject_pair(
                suffix,
                {"objects": [{"name": "one"}, {"nested": {"error_type": "backend"}}]},
            )

    def test_list_errors_prevent_all_target_reads(self):
        for marker in FAILURES:
            for targets in sides(3):
                row = dict(self.page["objects"][0], **marker)
                page = dict(self.page, objects=[row])
                self.overrides = {i: (200, page, {}) for i in targets}
                self.stopped(4)

    def test_list_metadata_and_named_capability_exceptions_are_narrow(self):
        for marker in (
            {" NEXT ": "hidden"},
            {"error_point": None},
            {"unsupported": True},
        ):
            page = dict(self.page, meta=dict(self.page["meta"], **marker))
            for targets in sides(3):
                self.overrides = {i: (200, page, {}) for i in targets}
                self.stopped(4)
        for data in (
            {"supported": False},
            {"objects": [{"supported": False}]},
            {"example": {"error_point": None}},
            {"example": {"unsupported": True}},
        ):
            self.reject_pair("service-capabilities/", {"services": data})

    def test_settings_errors_and_malformed_optional_values(self):
        for marker in (
            *FAILURES,
            {"enabled": 1},
            {"retention_days": False},
            {"max_events": "1000"},
            {"objects": []},
            {" Status ": False},
            {" Enabled ": False},
            {" REVISION": 2},
            {" EVENTS ": []},
            {"max_events": 100001},
            {"retention_days": 0},
        ):
            self.reject_pair("traffic-reporting/", dict(revision=1, **marker))
        self.reject_pair("ha/", {"enabled": False, "error_point": None})

    def test_ipsec_sdk_result_after_unwrap_must_match(self):
        original = fixture.runner.VirtualRouter.ipsec_capabilities

        def damaged(*args):
            return dict(original(*args), error_type="backend")

        with patch.object(fixture.runner.VirtualRouter, "ipsec_capabilities", damaged):
            with self.assertRaises(fixture.runner.Stop):
                fixture.runner.check(self.data, fixture.AUTH)
        self.assertEqual(len(self.requests), 12)
        self.assertNotIn("ipsec_capabilities paired", self.output.getvalue())

    def test_nested_capability_flags_are_not_failure_records(self):
        self.payloads[fixture.ROUTER + "service-capabilities/"] = {
            "services": {"ha": {"supported": False}, "vpn": {"enabled": False}},
            "limits": {"max": 5},
            "objects": [],
        }
        self.payloads[fixture.ROUTER + "ipsec/capabilities/"] = {
            "objects": [{"features": {"example": {"supported": False}}}]
        }
        self.payloads[fixture.ROUTER + "traffic-reporting/"] = {"revision": 4}
        fixture.runner.check(self.data, fixture.AUTH)
        self.assertEqual(len(self.requests), 24)
        self.assertEqual(self.output.getvalue().count("paired 200"), 10)
