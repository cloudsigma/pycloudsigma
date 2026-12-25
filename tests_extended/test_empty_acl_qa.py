"""Synthetic empty-ACL lifecycle safety cases; the runner never contacts NEXT."""

import json
import os
import unittest
import uuid
from unittest.mock import patch

from tests_extended import test_next_extended as base


class EmptyAclTests(unittest.TestCase):
    def setUp(self):
        self.fixture = base.Extended(methodName="test_schedule_and_manual_selection")
        self.fixture.setUp()
        provider = self.fixture.fake
        original_send = provider.send
        provider.acl_responses = []
        self.addCleanup(self.fixture.doCleanups)

        def send(request, **kwargs):
            path = base.urlsplit(request.url).path.split("/api/2.0/", 1)[-1]
            if path.startswith("acls/") or path.startswith("acls?"):
                method = request.method
                provider.calls.append((method, request.url))
                if method != "GET":
                    body = json.loads(request.body) if request.body else None
                    provider.writes.append(("acls", method, body))
                if method == "POST":
                    record = json.loads(request.body)["objects"][0]
                    key = str(uuid.uuid4())
                    record.update(uuid=key, owner={"uuid": base.OWNER}, resource_uri=f"/api/2.0/acls/{key}/")
                    provider.keys["acls"] = key
                    provider.db["acls"] = record
                    reply, code = {"objects": [record]}, 201
                elif method == "PUT":
                    provider.db["acls"].update(json.loads(request.body))
                    reply, code = provider.db["acls"], 200
                elif method == "DELETE":
                    del provider.db["acls"]
                    reply, code = None, 204
                elif "acls" in provider.db:
                    reply, code = provider.db["acls"], 200
                else:
                    reply, code = [{"error_type":"notexist","error_message":"synthetic","error_point":None}], 404
                reply, code = provider.alter("acls", method, reply, code)
                provider.acl_responses.append((method, code))
                wire = base.requests.Response()
                wire.url, wire.request, wire.status_code = request.url, request, code
                wire.headers["Content-Type"] = "application/json; charset=utf-8"
                data = b"" if code == 204 else json.dumps(reply).encode()
                wire.raw = base.HTTPResponse(body=base.io.BytesIO(data), preload_content=False)
                return wire
            return original_send(request, **kwargs)
        provider.send = send
        self.acl_patch = patch.object(base.requests.adapters.HTTPAdapter, "send", side_effect=provider.send)
        self.acl_patch.start()
        self.addCleanup(self.acl_patch.stop)

    def run_mode(self, mode):
        return self.fixture.run_mode(mode)

    @property
    def fake(self):
        return self.fixture.fake

    def test_empty_acl_create_rename_delete_and_paired_absence(self):
        self.assertTrue(self.run_mode("acl"))
        writes = [(kind, method, body) for kind, method, body in self.fake.writes]
        self.assertEqual([x[:2] for x in writes], [("acls", "POST"), ("acls", "PUT"), ("acls", "DELETE")])
        self.assertEqual(set(writes[0][2]), {"objects"})
        self.assertEqual(set(writes[0][2]["objects"][0]), {"meta", "grantees", "rules", "tags", "name"})
        self.assertTrue(any(event.get("event") == "absence_confirmed" and event.get("kind") == "acls" and event.get("direct") == 404 and event.get("sdk") == 404 for event in self.fake.events))
        self.assertFalse(self.fake.db)

    def test_acl_schedule_and_wrong_pin_never_mutate(self):
        self.assertEqual(base.qa.selection(dict(base.CONTEXT, NEXT_SCENARIO="acl")), "acl")
        workflow = (base.Path(base.qa.__file__).resolve().parents[1] / ".github/workflows/next-extended.yml").read_text()
        self.assertIn("options: [reads, snapshot, server, acl]", workflow)
        with patch.dict(os.environ, dict(base.CONTEXT, NEXT_SCENARIO="acl", GITHUB_EVENT_NAME="schedule"), clear=True):
            with self.assertRaises(base.qa.Stop):
                base.qa.selection(os.environ)
        self.fixture.overrides = {"CLOUDSIGMA_QA_ACCOUNT_UUID": "00000000-0000-0000-0000-000000000001"}
        self.assertFalse(self.run_mode("acl"))
        self.assertFalse(self.fake.writes)

    def test_grant_or_unknown_association_blocks_rename_and_delete(self):
        self.fake.alter = lambda k, m, v, c: (dict(v, grantees=[{"uuid": "other"}]), c) if k == "acls" and m == "GET" and c == 200 and isinstance(v, dict) else (v, c)
        self.assertFalse(self.run_mode("acl"))
        self.assertGreaterEqual(sum(method == "GET" and code == 200 for method, code in self.fake.acl_responses), 1)
        self.assertEqual([m for k, m, _ in self.fake.writes if k == "acls"], ["POST"])

    def test_acl_partial_response_freezes_cleanup(self):
        def alter(k, m, v, c):
            if k == "acls" and m == "GET" and c == 200 and isinstance(v, dict):
                v = dict(v)
                v.pop("rules", None)
            return v, c
        self.fake.alter = alter
        self.assertFalse(self.run_mode("acl"))
        self.assertGreaterEqual(sum(method == "GET" and code == 200 for method, code in self.fake.acl_responses), 1)
        self.assertEqual([m for k, m, _ in self.fake.writes if k == "acls"], ["POST"])

    def test_acl_acknowledgement_requires_complete_identity_and_empty_projection(self):
        mutations = (
            lambda obj: obj.pop("owner"),
            lambda obj: obj.pop("resource_uri"),
            lambda obj: obj.pop("grantees"),
            lambda obj: obj.update(rules=[{"permission": "read"}]),
            lambda obj: obj.update(tags=["synthetic"]),
            lambda obj: obj.update(meta={"unexpected": True}),
            lambda obj: obj.update(relationships=[{"uuid": "other"}]),
            lambda obj: obj.update(owner={"uuid": "00000000-0000-0000-0000-000000000002"}),
        )
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                self.doCleanups()
                self.setUp()
                original = self.fake.alter

                def alter(kind, method, value, code):
                    if kind == "acls" and method == "POST" and code == 201:
                        value = {"objects": [dict(value["objects"][0])]}
                        mutate(value["objects"][0])
                    return original(kind, method, value, code)

                self.fake.alter = alter
                self.assertFalse(self.run_mode("acl"))
                self.assertEqual([m for k, m, _ in self.fake.writes if k == "acls"], ["POST"])

    def test_acl_acknowledgement_rejects_nonempty_grants_and_projection_omissions(self):
        for field, value in (("grantees", [{"uuid": "other"}]),
                             ("rules", [{"permission": "write"}]),
                             ("tags", ["tag"]), ("meta", {"flag": True})):
            with self.subTest(field=field):
                self.doCleanups()
                self.setUp()

                def alter(kind, method, reply, code):
                    if kind == "acls" and method == "POST" and code == 201:
                        reply = {"objects": [dict(reply["objects"][0], **{field: value})]}
                    return reply, code

                self.fake.alter = alter
                self.assertFalse(self.run_mode("acl"))
                self.assertEqual([m for k, m, _ in self.fake.writes if k == "acls"], ["POST"])

    def test_acl_create_and_rename_bodies_have_exact_values(self):
        self.assertTrue(self.run_mode("acl"))
        writes = [(method, body) for kind, method, body in self.fake.writes if kind == "acls"]
        self.assertEqual(writes[0][0], "POST")
        self.assertEqual(set(writes[0][1]), {"objects"})
        post = writes[0][1]["objects"][0]
        self.assertEqual({key: post[key] for key in ("meta", "grantees", "rules", "tags")},
                         {"meta": {}, "grantees": [], "rules": [], "tags": []})
        self.assertEqual(set(post), {"meta", "grantees", "rules", "tags", "name"})
        self.assertTrue(post["name"].startswith("pycloudsigma-qa-"))
        self.assertEqual(writes[1][0], "PUT")
        put = writes[1][1]
        self.assertEqual({key: put[key] for key in ("meta", "grantees", "rules", "tags")},
                         {"meta": {}, "grantees": [], "rules": [], "tags": []})
        self.assertEqual(set(put), {"meta", "grantees", "rules", "tags", "name"})
        self.assertEqual(put["name"], post["name"] + "-updated")

    def test_acl_wrong_class_key_and_action_stop_before_dispatch(self):
        run = base.qa.Lifecycle(base.AUTH, "acl", self.fake.emit)
        run.owner = base.OWNER
        run.principal = base.OWNER
        run.owned["acls"] = "00000000-0000-0000-0000-000000000003"
        cases = (
            (base.qa.resource.Profile, "acls/00000000-0000-0000-0000-000000000003/", "get", "00000000-0000-0000-0000-000000000003", None, None),
            (base.qa.resource.Acls, "acls/00000000-0000-0000-0000-000000000004/", "get", "00000000-0000-0000-0000-000000000004", None, None),
            (base.qa.resource.Acls, "acls/00000000-0000-0000-0000-000000000003/", "create_definition", "00000000-0000-0000-0000-000000000003", None, None),
            (base.qa.resource.Acls, "acls/00000000-0000-0000-0000-000000000003/", "get", "00000000-0000-0000-0000-000000000003", {"limit": 1}, None),
            (base.qa.resource.Acls, "acls/00000000-0000-0000-0000-000000000003/", "delete", "00000000-0000-0000-0000-000000000003", None, {}),
        )
        for cls, path, action, key, query, data in cases:
            with self.subTest(action=action, query=bool(query), body=bool(data)):
                before = len(self.fake.calls)
                with self.assertRaises(base.qa.Stop):
                    run.call(cls, path, True, action=action, key=key, query=query, data=data)
                self.assertEqual(len(self.fake.calls), before)

    def test_acl_ambiguous_delete_is_not_replayed(self):
        self.fake.alter = lambda k, m, v, c: (v, 500) if k == "acls" and m == "DELETE" and c == 204 else (v, c)
        self.assertFalse(self.run_mode("acl"))
        self.assertEqual([m for k, m, _ in self.fake.writes if k == "acls" and m == "DELETE"], ["DELETE"])

    def test_acl_prepared_transport_body_is_exact(self):
        self.assertTrue(self.run_mode("acl"))
        posts = [body for kind, method, body in self.fake.writes if kind == "acls" and method == "POST"]
        puts = [body for kind, method, body in self.fake.writes if kind == "acls" and method == "PUT"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(set(posts[0]["objects"][0]), {"meta", "grantees", "rules", "tags", "name"})
        self.assertEqual(len(puts), 1)
        self.assertEqual(set(puts[0]), {"meta", "grantees", "rules", "tags", "name"})


if __name__ == "__main__":
    unittest.main()
