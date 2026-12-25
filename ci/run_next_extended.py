"""Trusted NEXT diagnostics. Never accept an endpoint, resource ID or write body."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
import json
import logging
import math
import os
from pathlib import Path
import secrets
import resource as limits
import signal
import string
import sys
import time
import uuid
import warnings

if __name__ == "__main__":
    limits.setrlimit(limits.RLIMIT_CORE, (0, 0))
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    os.environ["CLOUDSIGMA_CONFIG"] = "/dev/null"

import requests
from cloudsigma import conf, errors, resource
from cloudsigma.virtual_router import VirtualRouter

BASE = "https://next.cloudsigma.com/api/2.0/"
TIMEOUT = (4, 10)
LIMIT = 96
MAX_BYTES = 1 << 20
REQUEST_SECONDS = 18
APPROVAL_SECONDS = 300
OPERATOR = "rjcloudsigma"
OPERATOR_ID = "8023624"
POLL_PAIRS = 6
REPO = "cloudsigma/pycloudsigma"
MASTER = "refs/heads/master"
KINDS = {
    "drives": resource.Drive,
    "servers": resource.Server,
    "snapshots": resource.Snapshot,
}
PAGES = {**KINDS, "locations": resource.Locations, "virtual_routers": VirtualRouter}
# A literal allowlist, not discovery. No detail, pagination links or router targets.
PLAN = (
    [
        ("profile/", resource.Profile, "get", {}),
        ("logs/schema/", resource.AuditLog, "get_schema", {}),
    ]
    + [
        (kind + "/", cls, "list_raw", query)
        for kind, cls in PAGES.items()
        for query in ({"limit": 1}, {"limit": 1, "offset": 1})
    ]
    + [
        ("virtual_routers/packages/", VirtualRouter, "packages", {}),
        ("virtual_routers/schema/", VirtualRouter, "get_schema", {}),
    ]
)


class Stop(Exception):
    """Do not include exception text or provider data in receipts."""


def require(ok):
    if not ok:
        raise Stop()


def identity(value):
    require(
        isinstance(value, str)
        and str(uuid.UUID(value)) == value
        and uuid.UUID(value).int
    )
    return value


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def unique(items):
    result = dict(items)
    require(len(result) == len(items))
    return result


def finite(token):
    value = float(token)
    require(math.isfinite(value))
    return value


def decode(data):
    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="strict")
    return json.loads(
        data, object_pairs_hook=unique, parse_constant=finite, parse_float=finite
    )


ERROR_MARKERS = {
    "error",
    "errors",
    "error_message",
    "error_type",
    "error_point",
    "exception",
    "traceback",
}


def check_nested_errors(value):
    if isinstance(value, dict):
        for key, child in value.items():
            require(key.strip().casefold() not in ERROR_MARKERS)
            check_nested_errors(child)
    elif isinstance(value, list):
        for child in value:
            check_nested_errors(child)


def record(obj):
    # Flags describe the result record, not arbitrary nested capabilities.
    # Do not scan schema field names: audit legitimately defines error_type.
    require(isinstance(obj, dict) and obj)
    check_nested_errors(obj)
    for key, value in obj.items():
        marker = key.strip().casefold()
        require(marker != "objects")
        if marker in ("success", "supported"):
            require(value is True)
        elif marker == "unsupported":
            require(value is False)
        elif marker == "status":
            require(
                isinstance(value, str)
                and value.strip()
                and value.strip().casefold()
                not in ("error", "failed", "failure", "unsupported")
            )
    return obj


def singleton(raw):
    require(isinstance(raw, dict))
    if "objects" in raw:
        require(set(raw) == {"objects"})
        items = raw["objects"]
        require(isinstance(items, list) and len(items) == 1)
        raw = items[0]
    return record(raw)


def reference(obj, kind, key):
    require(isinstance(obj, dict) and set(obj) <= {"uuid", "resource_uri"})
    require(identity(obj["uuid"]) == key)
    check_uri(obj, kind, key)


def check_uri(obj, kind, key):
    if "resource_uri" in obj:
        require(obj["resource_uri"] == f"/api/2.0/{kind}/{key}/")


@contextmanager
def deadline(end):
    # Linux Actions, single main thread. Socket read timeout alone resets with
    # every trickle of data; interrupt DNS, TLS, headers and body as well.
    def expired(*_):
        raise Stop()

    remaining = end - time.monotonic()
    require(remaining > 0)
    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, remaining)
        yield
        require(time.monotonic() < end)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def operator(env):
    require(env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == OPERATOR)
    require(env["GITHUB_ACTOR_ID"] == OPERATOR_ID)


def approval(env):
    operator(env)
    values = [env["NEXT_AUTHORIZED_AT"], env["NEXT_DISPATCH_EPOCH"]]
    require(all(len(v) == 10 and v.isascii() and v.isdigit() for v in values))
    issued, created = map(int, values)
    require(0 <= created - issued <= 60)
    require(created <= time.time() < issued + APPROVAL_SECONDS)
    return issued + APPROVAL_SECONDS


def schema(path, value):
    # Compare the semantic contract, not mutable prose or location defaults.
    source = {
        "logs/schema/": "audit_logs",
        "virtual_routers/schema/": "virtualrouters",
    }[path]
    root = Path(__file__).resolve().parents[1] / "api_contract" / "sources"
    blocks = decode((root / f"{source}.json").read_bytes())["blocks"]
    (expected,) = [block["schema"] for block in blocks if "schema" in block]
    require(isinstance(value, dict) and set(value) == set(expected))
    for key in ("allowed_list_http_methods", "allowed_detail_http_methods"):
        actual = value[key]
        require(isinstance(actual, list) and sorted(actual) == sorted(expected[key]))
    require(value["default_format"] == expected["default_format"])
    require(type(value["default_limit"]) is int and value["default_limit"] > 0)
    filtering = value["filtering"]
    require(
        isinstance(filtering, dict) and set(filtering) == set(expected["filtering"])
    )
    require(all(isinstance(rule, str) and rule.strip() for rule in filtering.values()))
    descriptors(value["fields"], expected["fields"])


def descriptors(actual, expected):
    require(isinstance(actual, dict) and set(actual) == set(expected))
    for name, spec in expected.items():
        item = actual[name]
        require(isinstance(item, dict) and set(item) == set(spec))
        require(item["type"] == spec["type"] and isinstance(item["help_text"], str))
        for key in ("required", "readonly"):
            require(item[key] is spec[key])
        # Only runtime.stats has a reviewed container default (an empty map).
        # No arbitrary nested payloads in defaults, even on matching wires.
        default = item["default"]
        if isinstance(spec["default"], dict):
            require(default == spec["default"])
        else:
            require(default is None or type(default) in (str, bool, int, float))
        if "fields" in spec:
            descriptors(item["fields"], spec["fields"])


MODERN_ROUTER_FIELDS = {
    "applied_configuration_version": ("integer", True, True, "str", False),
    "config_error": ("dict", False, True, "str", False),
    "config_error_code": ("string", False, True, "str", False),
    "config_pending_seconds": ("integer", True, True, "str", False),
    "config_pending_since": ("string", True, True, "str", False),
    "config_status": ("string", True, True, "str", False),
    "configuration": ("related", True, False, "str", True),
    "desired_configuration_version": ("integer", True, True, "str", False),
    "jobs": ("related", True, True, "str", False),
    "owner": ("related", True, True, "NoneType", False),
    "package": ("string", True, True, "str", False),
    "registration_status": ("string", True, True, "str", False),
    "resource_uri": ("string", True, True, "str", False),
    "state": ("string", False, True, "NoneType", False),
    "status": ("string", False, True, "str", False),
    "subscription_id": ("integer", True, True, "str", False),
    "type": ("string", True, False, "str", False),
    "uuid": ("string", True, True, "NoneType", False),
    "workflow_revision": ("integer", True, True, "str", False),
}
MODERN_ROOT_KEYS = {
    "allowed_detail_http_methods", "allowed_list_http_methods", "default_format",
    "default_limit", "filtering", "fields", "ordering",
}


def modern_router_schema(value):
    """Strict validator for the observed modern /virtual_routers/schema/ contract."""
    require(isinstance(value, dict) and set(value) == MODERN_ROOT_KEYS)
    list_methods = value["allowed_list_http_methods"]
    detail_methods = value["allowed_detail_http_methods"]
    require(isinstance(list_methods, list) and sorted(list_methods) == ["delete", "get", "post", "put"])
    require(isinstance(detail_methods, list) and sorted(detail_methods) == ["delete", "get", "put"])
    require(value["ordering"] == ["uuid", "name"])
    require(value["default_format"] == "application/json")
    require(type(value["default_limit"]) is int and value["default_limit"] > 0)
    filters = value["filtering"]
    require(isinstance(filters, dict) and set(filters) == {"name", "name__contains", "tag", "uuid"})
    require(all(isinstance(rule, str) and rule.strip() for rule in filters.values()))
    fields = value["fields"]
    require(isinstance(fields, dict) and set(fields) == set(MODERN_ROUTER_FIELDS))
    for name, (field_type, required, readonly, default_type, nested) in MODERN_ROUTER_FIELDS.items():
        descriptor = fields[name]
        keys = {"default", "help_text", "readonly", "required", "type"}
        if nested:
            keys.add("fields")
        require(isinstance(descriptor, dict) and set(descriptor) == keys)
        require(descriptor["type"] == field_type)
        require(type(descriptor["required"]) is bool and descriptor["required"] is required)
        require(type(descriptor["readonly"]) is bool and descriptor["readonly"] is readonly)
        require(isinstance(descriptor["help_text"], str))
        require(type(descriptor["default"]).__name__ == default_type)
        if nested:
            require(descriptor["fields"] == {})


def collection(value):
    if isinstance(value, dict):
        if "objects" not in value:
            record(value)
            return
        require(set(value) <= {"objects", "meta"})
        if "meta" in value:
            record(value["meta"])
        value = value["objects"]
    require(isinstance(value, list))
    for row in value:
        record(row)


def shape(value):
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shape(v) for v in value]
    return type(value)


def selection(env, *, check_age=True):
    require(env["GITHUB_REPOSITORY"] == REPO and env["GITHUB_REF"] == MASTER)
    require(
        env["GITHUB_WORKFLOW_REF"]
        == f"{REPO}/.github/workflows/next-extended.yml@{MASTER}"
    )
    event = env["GITHUB_EVENT_NAME"]
    mode = env["NEXT_SCENARIO"]
    require(event in ("schedule", "workflow_dispatch"))
    if mode == "reads":
        require(env["NEXT_ACK"] == "false")
    else:
        require(mode in ("snapshot", "server", "acl") and event == "workflow_dispatch")
        require(env["NEXT_ACK"] == "true" and env["GITHUB_RUN_ATTEMPT"] == "1")
        operator(env)
        if check_age:
            approval(env)
    return mode


def dispatch(env):
    # Separate metadata-only step: the read token is never given to a NEXT
    # request, and the QA credentials are not in this step's environment.
    require(selection(env, check_age=False) in ("server", "snapshot", "acl"))
    run_id = env["GITHUB_RUN_ID"]
    require(run_id.isascii() and run_id.isdigit() and 0 < len(run_id) <= 20)
    require(env["GH_TOKEN"])
    conn = http.client.HTTPSConnection("api.github.com", timeout=10)
    with deadline(time.monotonic() + REQUEST_SECONDS):
        try:
            conn.request(
                "GET",
                f"/repos/{REPO}/actions/runs/{run_id}",
                headers={
                    "Authorization": "Bearer " + env["GH_TOKEN"],
                    "User-Agent": "pycloudsigma-next-extended",
                    "Accept": "application/vnd.github+json",
                    "Accept-Encoding": "identity",
                    "Cache-Control": "no-cache",
                },
            )
            reply = conn.getresponse()
            require(reply.status == 200)
            raw = bounded(reply, reply.headers)
            row = decode(raw)
        finally:
            conn.close()
    require(type(row["id"]) is int and str(row["id"]) == run_id)
    require(type(row["run_attempt"]) is int and row["run_attempt"] == 1)
    require(row["event"] == "workflow_dispatch" and row["head_branch"] == "master")
    require(
        row["head_sha"] == env["GITHUB_SHA"]
        and row["path"] == ".github/workflows/next-extended.yml"
    )
    for who in (row["actor"], row["triggering_actor"]):
        require(
            who["login"] == OPERATOR
            and type(who["id"]) is int
            and str(who["id"]) == OPERATOR_ID
        )
    created = datetime.strptime(row["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    epoch = str(int(created.timestamp()))
    approval(dict(env, NEXT_DISPATCH_EPOCH=epoch))
    return epoch


# Only Guard.capture may issue this evidence, never a bare HTTP status.
ABSENT = object()


def absence_error(value):
    # Accept exactly one absence statement. Never search a mixed document for
    # a favourable category: wrappers cannot have siblings, and descriptor
    # values must be scalars, so nested conflicts cannot survive validation.
    if isinstance(value, dict) and set(value) in ({"error"}, {"errors"}):
        if isinstance(value.get("error"), str):
            require(value["error"].strip().casefold() in ("not found", "not found."))
            return
        value = next(iter(value.values()))
    if isinstance(value, list):
        require(len(value) == 1)
        value = value[0]
    require(isinstance(value, dict) and value.get("error_type") == "notexist")
    require(set(value) <= {"error_type", "error_message", "error_point"})
    require(isinstance(value.get("error_message", ""), str))
    require(value.get("error_point") is None or isinstance(value["error_point"], str))


def bounded(stream, headers, **options):
    require(headers.get("Content-Encoding", "identity").lower() == "identity")
    length = headers.get("Content-Length")
    if length is not None:
        require(
            "Transfer-Encoding" not in headers and length.isascii() and length.isdigit()
        )
        require(int(length) <= MAX_BYTES)
    # Bound even errors and redirects before any requests decoder sees them.
    data = stream.read(MAX_BYTES + 1, **options)
    require(len(data) <= MAX_BYTES and (length is None or len(data) == int(length)))
    return data


class Guard(requests.Session):
    """One prepared request, checked *after* SDK URL and body construction."""

    def __init__(self, run, url, method, body, kind, *, single=True):
        super().__init__()
        self.trust_env = False
        self.run, self.url, self.method = run, url, method
        self.body = None if body is None else encode(body)
        self.kind = kind
        self.single = single
        self.headers["Accept-Encoding"] = "identity"
        self.expected = (
            requests.Request(method, url, auth=run.auth)
            .prepare()
            .headers["Authorization"]
        )
        self.data = None
        self.used = False
        self.wire = None

    def check_request(self, request, options):
        require(not self.used and not self.trust_env and options.get("verify") is True)
        require(not options.get("proxies") and not options.get("cert"))
        require(
            options.get("allow_redirects") is False
            and options.get("timeout") == TIMEOUT
        )
        require(self.get_adapter(self.url).max_retries.total == 0)
        require(request.url == self.url and request.method == self.method)
        require(request.headers.get("Authorization") == self.expected)
        require(
            request.headers.get("Accept-Encoding") == "identity"
            and "Host" not in request.headers
        )
        require("Cookie" not in request.headers)
        require(
            (None if request.body is None else encode(decode(request.body)))
            == self.body
        )
        require(request.headers.get("Content-Type") == "application/json")
        require(
            "Transfer-Encoding" not in request.headers and "OTP" not in request.headers
        )

    def send(self, request, **options):
        try:
            self.check_request(request, options)
        except Exception:
            self.run.halted = True
            raise Stop() from None
        self.used = True
        self.run.before_send(self.kind, self.method)
        # Session.send may consume a redirect body while preparing Response.next,
        # even with allow_redirects=False. Go straight to the no-retry adapter.
        end = min(self.run.end(), time.monotonic() + REQUEST_SECONDS)
        with deadline(end):
            response = self.get_adapter(self.url).send(
                request, stream=True, timeout=TIMEOUT, verify=True, proxies={}
            )
            try:
                with response:
                    self.capture(response)
                self.wire = response
            except Exception:
                self.run.halted = True
                raise Stop() from None
        return response

    def capture(self, response):
        headers = response.headers
        data = bounded(response.raw, headers, decode_content=False)
        text = data.decode("utf-8", errors="strict")
        status = response.status_code
        mime = headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if status == 204:
            require(not data)
        elif 200 <= status < 300:
            require(mime == "application/json")
            raw = decode(text)
            self.data = singleton(raw) if self.single else raw
        elif status == 404:
            # Both GETs must independently prove absence before custody ends.
            require(data and mime == "application/json")
            absence_error(decode(text))
            self.data = ABSENT
        elif status >= 400 and data and mime == "application/json":
            decode(text)
        response.encoding = "utf-8"
        response._content, response._content_consumed = data, True


class Run:
    def __init__(self, auth, mode, emit):
        self.auth, self.mode, self.emit = auth, mode, emit
        self.start = time.monotonic()
        self.calls = 0
        self.writes = set()
        self.halted = self.cancelled = self.cleaning = False

    def end(self):
        return self.start + (480 if self.cleaning else 180)

    def wait(self, seconds):
        require(not self.halted and time.monotonic() + seconds < self.end())
        time.sleep(seconds)

    def before_send(self, kind, method):
        if self.calls:
            self.wait(0.65)
        require(not self.halted and self.calls < (LIMIT if self.cleaning else 44))
        require(self.cleaning or not self.cancelled)
        require(time.monotonic() < self.end())
        if method != "GET":
            allowed = {"server": ("servers",), "snapshot": ("drives", "snapshots"), "acl": ("acls",)}
            require(kind in allowed.get(self.mode, ()))
            require(method in (("DELETE",) if self.cleaning else ("POST", "PUT")))
            require((kind, method) not in self.writes)
            require(self.principal is not None and self.owner == self.principal)
            if not self.cleaning:
                require(
                    time.time() < self.expires
                    and time.monotonic() < self.authorization_end
                )
            self.writes.add((kind, method))
        self.calls += 1

    def call(self, cls, path, sdk, *, action="get", key=None, data=None, query=None):
        method = {
            "create": "POST",
            "create_definition": "POST",
            "update": "PUT",
            "delete": "DELETE",
        }.get(action, "GET")
        kind = path.partition("/")[0]
        if kind == "acls":
            require(self.mode == "acl" and self.owner is not None)
            require(cls is resource.Acls)
            require(action in ("get", "create", "update", "delete"))
            require(query is None and (method in ("POST", "PUT") or data is None))
            require(path == "acls/" if method == "POST" else (key is not None and path == f"acls/{identity(key)}/"))
            if method != "POST":
                require(self.owned.get("acls") == key)
            else:
                require("acls" not in self.owned)
        elif key is not None:
            require(path == kind + "/" + identity(key) + "/")
        else:
            require(path in {p[0] for p in PLAN})
        if method != "GET":
            expected_cls = resource.Acls if kind == "acls" else KINDS[kind]
            require(sdk and cls is expected_cls and not query)
            require((key is None) == (method == "POST"))
            if kind == "acls" and method in ("POST", "PUT"):
                expected = dict(meta={}, grantees=[], rules=[], tags=[])
                if method == "POST":
                    expected["name"] = self.names["acls"][0]
                else:
                    expected["name"] = self.names["acls"][-1]
                require(data == expected)
        url = requests.Request(method, BASE + path, params=query).prepare().url
        body = {"objects": [data]} if action == "create" else data
        single = key is not None or method == "POST" or path == "profile/"
        with Guard(self, url, method, body, kind, single=single) as session:
            error = value = None
            try:
                if sdk:
                    obj = cls(
                        api_endpoint=BASE,
                        username=self.auth[0],
                        password=self.auth[1],
                        login_method="basic",
                        session=session,
                        timeout=TIMEOUT,
                        retry_attempts=1,
                        trust_env=False,
                    )
                    require(
                        obj.c._session is session
                        and not obj.c.request_log_level
                        and not obj.c.response_hook
                    )
                    args = [] if key is None else [key]
                    if data is not None:
                        args.append(data)
                    value = getattr(obj, action)(
                        *args, **({"query_params": query} if query else {})
                    )
                else:
                    session.get(
                        url,
                        auth=self.auth,
                        timeout=TIMEOUT,
                        allow_redirects=False,
                        headers={
                            "content-type": "application/json",
                            "user-agent": "CloudSigma turlo client",
                        },
                    )
            except Exception as exc:
                error = exc
            wire = session.wire
            if wire is None:
                self.emit("no_response", kind=kind, method=method, sdk=sdk)
                raise Stop()
            try:
                require(time.monotonic() < self.end())
                code = wire.status_code
                self.emit("wire", kind=kind, method=method, sdk=sdk, status=code)
                if (
                    code in (401, 403, 429)
                    or 300 <= code < 400
                    or "Retry-After" in wire.headers
                    or int(wire.headers.get("X-RateLimit-Remaining", "1")) <= 0
                ):
                    self.halted = True
                    raise Stop()
                if code >= 400:
                    if method != "GET":
                        self.halted = True
                    if sdk:
                        expected = (
                            errors.ServerError if code >= 500 else errors.ClientError
                        )
                        require(
                            type(error) is expected
                            and error.status_code == code
                            and error.message == wire.text
                        )
                    else:
                        require(error is None)
                    return code, session.data
                require(
                    error is None
                    and code
                    == {"GET": 200, "POST": 201, "PUT": 200, "DELETE": 204}[method]
                )
                if code == 204:
                    require(value is None)
                    return code, None
                if sdk:
                    require(encode(session.data) == encode(value))
                return code, session.data
            except Exception:
                # An invalid receipt or SDK mismatch cannot be repaired by a
                # later clean read, even inside the cleanup path.
                self.halted = True
                if (
                    method == "POST"
                    and wire.status_code == 201
                    and session.data is not None
                ):
                    self.recovery_hint(kind, session.data)
                raise Stop() from None

    def read_pair(self, path, cls, action, query):
        a, left = self.call(cls, path, False, query=query)
        b, right = self.call(cls, path, True, action=action, query=query)
        facts = dict(direct=a, sdk=b)
        if a != 200 or b != 200:
            return ("paired_http_error" if a == b else "divergence"), facts
        require(shape(left) == shape(right))
        facts["values_equal"] = encode(left) == encode(right)
        if action == "list_raw":
            for page in (left, right):
                collection(page)
                meta, items = page["meta"], page["objects"]
                if "limit" in meta:
                    require(
                        type(meta["limit"]) is int and meta["limit"] == query["limit"]
                    )
                if "total_count" in meta:
                    require(
                        type(meta["total_count"]) is int
                        and meta["total_count"] >= len(items)
                    )
                require(
                    type(meta["offset"]) is int
                    and meta["offset"] == query.get("offset", 0)
                )
                require(
                    isinstance(items, list)
                    and len(items) <= 1
                    and all(isinstance(i, dict) for i in items)
                )
            facts["empty"] = not right["objects"]
        elif action == "get":
            require(identity(left["uuid"]) == identity(right["uuid"]))
        elif action == "get_schema":
            require(facts["values_equal"])
            schema(path, right)
        else:
            collection(left)
            collection(right)
        return "paired_200", facts

    def reads(self):
        counts = dict(passed=0, failed=0, skipped=0)
        for path, cls, action, query in PLAN:
            facts = {}
            if self.halted or self.cancelled:
                result = "skipped"
                counts["skipped"] += 1
            else:
                try:
                    result, facts = self.read_pair(path, cls, action, query)
                except Exception:
                    result = "check_failed"
                    self.halted = True
                if result == "paired_200":
                    counts["passed"] += 1
                else:
                    counts["failed"] += 1
                    if path == "profile/":
                        self.halted = True
            self.emit("pair", route=path, **query, result=result, **facts)
        self.emit(
            "summary", **counts, calls=self.calls, router_fixture="not_authorized"
        )
        return counts["passed"] == len(PLAN) and not self.cancelled


class LiveRun(Run):
    """The trusted live runner uses the modern router schema, never the old snapshot."""

    def read_pair(self, path, cls, action, query):
        if path != "virtual_routers/schema/":
            return super().read_pair(path, cls, action, query)
        a, left = self.call(cls, path, False, query=query)
        b, right = self.call(cls, path, True, action=action, query=query)
        facts = dict(direct=a, sdk=b)
        if a != 200 or b != 200:
            return ("paired_http_error" if a == b else "divergence"), facts
        require(shape(left) == shape(right))
        facts["values_equal"] = encode(left) == encode(right)
        require(facts["values_equal"])
        modern_router_schema(right)
        return "paired_200", facts


class Lifecycle(Run):
    """IDs enter custody only via this run's validated single-create responses."""

    def __init__(self, auth, mode, emit):
        super().__init__(auth, mode, emit)
        self.owner = self.principal = self.expires = None
        self.owned = {}
        self.pending = set()
        self.retired = None
        self.names = {}

    def recovery_hint(self, kind, obj):
        # Validated wire identity only; never transfer custody on SDK divergence.
        if obj.get("name") in self.names[kind]:
            key = identity(obj["uuid"])
            if key not in self.owned.values():
                self.emit(
                    "unconfirmed_fingerprint",
                    kind=kind,
                    fingerprint=hashlib.sha256(key.encode("ascii")).hexdigest(),
                )

    def verify(self, kind, obj, key, *, acknowledgement=False):
        # A short acknowledgement confers custody, NOT permission to mutate.
        # Reject even partial contradictions; only complete GETs prove isolation.
        try:
            require(identity(obj["uuid"]) == key and obj["name"] in self.names[kind])
            check_uri(obj, kind, key)
            if not acknowledgement or "owner" in obj:
                reference(obj["owner"], "user", self.owner)
            require(
                not {"parent", "parent_uuid", "owner_uuid", "drive_uuid"}.intersection(
                    obj
                )
            )
            if kind != "snapshots":
                require("drive" not in obj)
            if kind != "servers":
                require(not {"nics", "drives"}.intersection(obj))
            if kind == "acls":
                expected = dict(grantees=[], rules=[], tags=[], meta={})
                require(set(obj) == {"uuid", "resource_uri", "name", "owner", "grantees", "rules", "tags", "meta"})
            else:
                expected = dict(grantees=[], tags=[])
            if kind == "servers":
                expected.update(
                    drives=[],
                    nics=[],
                    pubkeys=[],
                    runtime=None,
                    status="stopped",
                    cpu=1000,
                    mem=2**29,
                    smp=1,
                )
                require(not obj.get("snapshots"))
            elif kind == "snapshots":
                if not acknowledgement or "drive" in obj:
                    reference(obj["drive"], "drives", self.owned["drives"])
                require("snapshots" not in obj)
            elif kind == "drives":
                expected.update(mounted_on=[], media="disk", size=2**30)
                if not acknowledgement or "snapshots" in obj:
                    children = obj["snapshots"]
                    child_key = self.owned.get("snapshots")
                    if children != []:
                        require(isinstance(children, list) and len(children) == 1)
                        child = children[0]
                        actual = identity(
                            child["uuid"] if isinstance(child, dict) else child
                        )
                        require(actual == (child_key or self.retired))
                        if isinstance(child, dict):
                            require(
                                set(child)
                                <= {"uuid", "resource_uri", "owner", "drive", "name"}
                            )
                            check_uri(child, "snapshots", actual)
                            if "owner" in child:
                                reference(child["owner"], "user", self.owner)
                            if "drive" in child:
                                reference(child["drive"], "drives", key)
                            if "name" in child:
                                require(child["name"] in self.names["snapshots"])
            for field, value in expected.items():
                if not acknowledgement or field in obj:
                    require(encode(obj[field]) == encode(value))
            require(
                not any(
                    obj.get(k)
                    for k in (
                        "public",
                        "subscriptions",
                        "backup_scheduler",
                        "remote_snapshots",
                        "mounts",
                        "network_interfaces",
                        "ips",
                        "vlans",
                        "gpus",
                        "firewall_policy",
                        "auto_start",
                        "licenses",
                        "allow_multimount",
                        "rules",
                    )
                )
            )
            ready = {
                "drives": "unmounted",
                "snapshots": "available",
                "servers": "stopped",
            }.get(kind)
            if ready and (not acknowledgement or "status" in obj):
                require(obj["status"] in (ready, "creating", "deleting"))
            if acknowledgement:
                return False
            if kind == "acls":
                return not obj.get("jobs")
            if kind == "drives" and bool(children) != bool(child_key):
                return False  # wait for the known child's association or removal
            return obj["status"] == ready and not obj.get("jobs")
        except Exception:
            self.halted = True
            raise Stop() from None

    def observed(self, kind, name=None, absence=False):
        key = self.owned[kind]
        values = []
        absent = 0
        for sdk in (False, True):
            cls = resource.Acls if kind == "acls" else KINDS[kind]
            code, obj = self.call(cls, f"{kind}/{key}/", sdk, key=key)
            if code == 404:
                if obj is not ABSENT:
                    self.halted = True
                    raise Stop()
                absent += 1
            else:
                require(code == 200)
                if self.verify(kind, obj, key):
                    values.append(obj["name"])
        if absent == 1 or (len(values) == 2 and values[0] != values[1]):
            self.halted = True
            raise Stop()
        if absence:
            return absent == 2
        return (
            len(values) == 2
            and values[0] == values[1]
            and (name is None or name == values[0])
        )

    def observe(self, kind, *, name=None, absence=False, before_write=False):
        for attempt in range(POLL_PAIRS):
            if attempt:
                self.wait(2)
            # Repeat the parent check too when child visibility lags. Never
            # reuse a parent observation from a previous polling attempt.
            if before_write and kind == "snapshots" and not self.observed("drives"):
                continue
            if self.observed(kind, name, absence):
                return
        raise Stop()

    def create(self, kind, fields):
        name = "pycloudsigma-qa-" + secrets.token_hex(16)
        self.names[kind] = [name]
        if kind == "snapshots":
            self.observe("drives")
            require(fields == {"drive": self.owned["drives"], "meta": {}})
        action = "create_definition" if kind == "snapshots" else "create"
        self.emit("create_intent", kind=kind, marker=name)
        self.pending.add(kind)
        try:
            code, obj = self.call(
                resource.Acls if kind == "acls" else KINDS[kind],
                kind + "/",
                True,
                action=action,
                data=dict(fields, name=name),
            )
        finally:
            # Only a local stop *before* transport is known not to have
            # created anything. A missing wire response is not such proof.
            if (kind, "POST") not in self.writes:
                self.pending.remove(kind)
                self.emit("create_not_sent", kind=kind)
        require(code == 201)
        key = identity(obj["uuid"])
        require(obj["name"] == name and key not in self.owned.values())
        self.owned[kind] = key
        self.emit(
            "acknowledged",
            kind=kind,
            fingerprint=hashlib.sha256(key.encode("ascii")).hexdigest(),
        )
        self.verify(kind, obj, key, acknowledgement=True)
        self.observe(kind, name=name)
        self.emit("isolated", kind=kind)

    def rename(self, kind, fields):
        key = self.owned[kind]
        self.observe(kind, before_write=True)
        name = self.names[kind][0] + "-updated"
        self.names[kind].append(name)
        self.emit("rename_intent", kind=kind, marker=name)
        code, obj = self.call(
            resource.Acls if kind == "acls" else KINDS[kind],
            f"{kind}/{key}/",
            True,
            action="update",
            key=key,
            data=dict(fields, name=name),
        )
        require(code == 200)
        self.verify(kind, obj, key, acknowledgement=True)
        if obj["name"] != name:
            self.halted = True
            raise Stop()
        self.observe(kind, name=name)
        self.emit("rename_verified", kind=kind)

    def remove(self, kind):
        key = self.owned[kind]
        self.observe(kind, before_write=True)
        self.emit("delete_intent", kind=kind)
        try:
            code, _ = self.call(
                resource.Acls if kind == "acls" else KINDS[kind], f"{kind}/{key}/", True, action="delete", key=key
            )
            require(code == 204)
        finally:
            # A lost DELETE response still fails the run. Only actual double
            # absence, never the acknowledgement, can release the parent.
            self.observe(kind, absence=True)
            if kind == "snapshots":
                self.retired = key
            del self.owned[kind]
            self.pending.remove(kind)
            self.emit("absence_confirmed", kind=kind, direct=404, sdk=404)

    def exercise(self):
        require(
            self.mode in ("server", "snapshot", "acl") and selection(os.environ) == self.mode
        )
        self.principal = identity(os.environ.pop("CLOUDSIGMA_QA_ACCOUNT_UUID"))
        self.expires = approval(os.environ)
        self.authorization_end = time.monotonic() + (self.expires - time.time())
        a, left = self.call(resource.Profile, "profile/", False)
        b, right = self.call(resource.Profile, "profile/", True)
        require(
            a == b == 200
            and self.principal == identity(left["uuid"]) == identity(right["uuid"])
        )
        self.owner = right["uuid"]
        for profile in (left, right):
            if "owner" in profile:
                reference(profile["owner"], "user", self.owner)
        self.emit("profile_verified")
        if self.mode == "server":
            password = "".join(
                secrets.choice(string.ascii_letters + string.digits) for _ in range(24)
            )
            fields = dict(
                cpu=1000, smp=1, mem=2**29, nics=[], drives=[], vnc_password=password
            )
            self.create("servers", fields)
            self.rename("servers", fields)
        elif self.mode == "snapshot":
            self.create("drives", dict(media="disk", size=2**30))
            self.create("snapshots", dict(drive=self.owned["drives"], meta={}))
            self.rename("snapshots", {})
        else:
            fields = dict(meta={}, grantees=[], rules=[], tags=[])
            self.create("acls", fields)
            self.rename("acls", fields)

    def lifecycle(self):
        passed = False
        cleanup_errors = []
        try:
            self.exercise()
            passed = True
        except Exception:
            self.emit("exercise_failed")
        finally:
            self.cleaning = True
            for kind in ("snapshots", "drives", "servers", "acls"):
                if kind not in self.owned:
                    continue
                if kind == "drives" and "snapshots" in self.pending:
                    self.emit("parent_retained")
                    continue
                try:
                    self.remove(kind)
                except Exception:
                    cleanup_errors.append(kind)
                    self.emit("cleanup_failed", kind=kind)
        ok = passed and not (self.cancelled or self.pending or cleanup_errors)
        self.emit(
            "summary",
            passed=ok,
            exercise_passed=passed,
            cleanup_errors=cleanup_errors,
            manual_review_required=sorted(self.pending),
            calls=self.calls,
        )
        return ok


def runner_for(mode, auth, emit):
    return (LiveRun if mode == "reads" else Lifecycle)(auth, mode, emit)


def main():
    require(sys.flags.isolated)
    require("site-packages" in Path(resource.__file__).resolve().parts)
    require(conf.CONFIG_LOCATION == "/dev/null" and not conf.config)
    if sys.argv[1:] == ["--verify-dispatch"]:
        epoch = dispatch(os.environ)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="ascii") as output:
            output.write(f"epoch={epoch}\n")
        return 0
    require(len(sys.argv) == 1)
    mode = selection(os.environ)
    auth = tuple(os.environ.pop("CLOUDSIGMA_QA_" + k) for k in ("USERNAME", "PASSWORD"))
    require(all(auth))
    # Fresh file only. Flush pre-write markers both to Actions logs and to
    # the artifact spool; never write provider identifiers or response bodies.
    with open("next-extended.jsonl", "x", encoding="ascii") as receipt:

        def emit(event, **fields):
            line = encode(dict(event=event, **fields))
            receipt.write(line + "\n")
            receipt.flush()
            os.fsync(receipt.fileno())
            print(line, flush=True)

        run = runner_for(mode, auth, emit)

        def cancel(*_):
            run.cancelled = True

        signal.signal(signal.SIGTERM, cancel)
        signal.signal(signal.SIGINT, cancel)
        emit("begin", scenario=mode)
        return 0 if (run.reads() if mode == "reads" else run.lifecycle()) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print('{"event":"local_failure","review_receipts":true}', flush=True)
        sys.exit(2)
