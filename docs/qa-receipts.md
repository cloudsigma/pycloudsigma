# Verifying post-merge QA receipts

These rules apply to the **Live QA acceptance** workflow's smoke, route and
owned tag/drive CLIs. They do not certify other scenarios or the PR read gate.
Verify the trusted repository, workflow, `master` ref, exact expected commit,
run ID, attempt, successful jobs and steps independently. Select one matching
artifact of each kind from that same execution. Never mix attempts, reuse a
previous success, or accept logs in place of a missing artifact. Reject stale,
ambiguous, truncated or malformed evidence. Decode UTF-8 JSON strictly: no
duplicate keys, non-finite values, unexpected fields or extra records. Test
booleans and integers by exact type, not coercion. Report only the failed
predicate, never the rejected data.

## Required public success evidence

- `smoke-<run_id>` → `smoke.json`: `passed: 5`, `failed: 0`, `skipped: 0`
  and `checks` containing just `name` and `status: "passed"` for each of
  `profile.get`, `locations.list`, `capabilities.list`, `usage.list`,
  `virtual_routers.list`, in order.
- `route-probe-<run_id>` → `route-probe.json`: `status: "passed"`, `failed: 0`,
  `endpoint: "https://next.cloudsigma.com/api/2.0/"` and `checks` in this order:
  `api_root` → `""`, `capabilities` → `capabilities/`, `cloud_status` →
  `cloud_status/`, `virtual_routers` → `virtual_routers/`. Each check contains
  that `name` and `path`, `status: "passed"`, `status_code: 200`, nonnegative
  integer `elapsed_ms`, `location_present: false` and `shape`. Shape is `{}`
  for non-JSON, `{"json":"invalid"}` on decode failure, or `type` (`dict`,
  `list`, `str`, `int`, `float`, `bool`, `NoneType`) with a nonnegative integer
  `key_count` for dictionaries or `count` for lists only. Shape is diagnostic;
  require a dictionary with `key_count` at least two for the router check,
  which also validates the raw collection in memory. No header
  values, request IDs, arbitrary endpoints or response bodies are public.
- `owned-resource-lifecycle-<run_id>` → `lifecycle.jsonl`: exactly **six**
  LF-terminated records in order, one triplet for `tags`, then one for `drive`.
  Every record has `scenario` and `run_name`. Require the same name within a triplet,
  full match `pycloudsigma-qa-[0-9a-f]{32}`, distinct across scenarios. The
  only additional fields allowed in each successive record are:

  1. `phase: "create_attempt"` (flushed before POST; no fingerprint).
  2. `phase: "create_acknowledged"` and `resource_sha256` (full match
     `[0-9a-f]{64}`).
  3. The identical `resource_sha256`, `status: "passed"`, `checks` exactly
     `["create","read_created","update","read_updated","delete_and_confirm_absence"]`
     and `cleanup` exactly `{"status":"deleted","absence_confirmed":true}`.

  Require distinct, nonzero fingerprints across the two scenarios. The deletion
  check reports an ownership read, **one** SDK DELETE with an empty HTTP 204
  and a subsequent singleton GET returning HTTP 404. The CLI rejects ambiguous
  404 evidence, including an extant object or a conflicting error category.
  Ordinary absence allows an empty body (no type or JSON), `{}`, a single
  `notexist` error (including a singleton list or error wrapper), or a sole
  `error` string meaning “not found” (case-insensitive, optional final period).
  The public receipt is
  not independent proof of the wire response or account. `absent` on the
  pre-DELETE GET is an idempotent cleanup result, not a successful CRUD test. It fails
  the scenario without issuing DELETE or starting the next scenario. A failed
  earlier operation remains a failure even if cleanup later succeeded.

## Tag-only absence contrast

An empty `text/html; charset=utf-8` **tag** GET 404 can be a candidate only
**after** the single SDK DELETE returned normally with a validated empty 204.
Require exactly zero bytes and an explicit `Content-Length: 0`; only case,
optional horizontal whitespace and quoting of UTF-8 are normalized. No
markup, whitespace body, extra parameters, ambiguous framing, duplicate
authoritative fields, redirects, cookies, challenge, retry, exhausted rate or range
signals. Require a stable API version and distinct request IDs. None of
these headers proves absence. The SDK must raise its fresh typed 404 for
that response, bound to the same authenticated detail URL as the last
isolated 200 and DELETE. No exception for drives, convergence, pre-delete
absence or a failed earlier step.

For this contrast only, check the still-unread response in the Requests hook.
Require matching field sets and exact values in the adapter and Requests.
Only `Vary` can repeat: every line must be a nonempty comma-separated list
of HTTP field-name tokens (horizontal whitespace around tokens is fine),
combined in order with exactly `, ` by Requests. Reject empty members,
wildcards, malformed names, or any other repeated field, even if identical.
`Vary` affects caches, not authentication or ownership.

Positive tag JSON (GET/PUT 200, POST 201, including the paired GETs) needs
one canonical bounded decimal length matching the actual bytes, or just
`Transfer-Encoding: chunked` (case-insensitive) and **no** length. Only
identity content coding. For chunked, require the pinned adapter's original
unread HTTP/1.1 stream, up to 4096 data chunks, 1–16 hexadecimal size digits,
exact CRLF delimiters and the complete zero chunk and final blank line.
No coding chains, trailers, extensions, early EOF or excess data within the
entity; cap the combined payload at 1 MiB before SDK decoding. Discard the
connection rather than reuse it. Never infer framing from already decoded
bytes. The empty 204 permits no transfer coding and length absent or exactly
zero; the HTML 404 always needs explicit zero and no transfer coding.

- Only after an acknowledged create, matching owner and successful rename,
  compare direct and installed-SDK profile/summary pairs. Require the exact
  configured email and canonical owner UUID in both profiles. A complete
  summary is one unfiltered page with integer offset zero, limit 100,
  `total_count` equal to the row count within that limit and no continuation.
  Check strict bounded JSON, canonical unique identities and links, unique
  names, exact short or full tag rows and matching views. Never follow links.
- Before DELETE, require the acknowledged UUID with only its renamed marker,
  not the original. Recheck ownership and empty associations with a fresh
  detail GET **after** the summary reads. Missing pre-evidence denies the
  HTML path, not independently authorized cleanup or ordinary JSON proof.
- After the candidate, require a second matching pair for that principal,
  with **exactly** the acknowledged row removed, neither invocation name
  present and all unrelated rows unchanged (row order is immaterial).
  Otherwise fail, retain receipts, stop before the next scenario and review
  privately. Never resend DELETE. These reads are not atomic and cannot
  independently establish the intended account or reconstruct a past run.

## Failure-only cleanup evidence

A failed final record can include a separate `cleanup_evidence` object for
`manual_review_required` or pre-delete `absent`. It never appears on a
successful cleanup or a creation event. It describes the **last** cleanup
operation, not a request log. Each poll starts with no observed status.

- `phase`: `pre_read`, `delete_invoked` or `absence_read` means intent at the
  SDK call boundary, **not** proof of dispatch, delivery or provider action.
  `pre_response`, `delete_response` or `absence_response` means the Requests
  response hook ran, even if reading or checking that response failed.
- `status_code`, when present, is the current hook's observed HTTP integer
  (100–599), not an exception attribute or proof of validation. Only during
  absence checks, `delete_status: 204` records an earlier observed 204 that
  passed the wire checks and whose SDK DELETE returned. Neither field proves
  removal. A rejected 404 never earns absence credit.
- `reason` identifies the check reached: `no_response` (no hook observation),
  `framing` (including stream read), `headers`, `status`, `body`, `mime`,
  `absence_shape`, `sdk` (after wire checks, including typed HTTP errors),
  `ownership_or_isolation`, `already_absent`, `not_converged` or `inventory`
  (corroboration failed; any reported 404 remains the detail status, not an
  inventory status). These are diagnostics, not a root-cause determination
  or a reason to retry.

Missing evidence is unknown. In particular, a conflict before cleanup may
prevent any cleanup read. Never infer a response from an earlier attempt or
from the absence of a diagnostic. The six-record success rules are unchanged.

## Private reconciliation after failure

`resource_sha256` is lowercase hex SHA-256 of the acknowledged canonical
lowercase hyphenated UUID's **ASCII bytes**, with no newline, prefix or salt.
The acknowledgement and final result carry it even if a later operation fails.
A create without an acknowledged UUID and matching name has no fingerprint.
Even a matching acknowledgement may be followed by an ownership conflict;
keep its fingerprint for investigation, not as permission to delete.
The CLI does not expose raw IDs; `run_scenario` results and its programmatic
callback still contain
private `resource_id` values after acknowledgement. `probe()` likewise retains
private headers. Never log those objects or enable HTTP tracing. Use only the
public CLI receipts for artifacts. A killed process may leave incomplete logs.

For `manual_review_required`, `absent`, missing evidence or any uncertainty,
keep the dedicated QA account exclusive and pause new mutations. An authorized
operator can privately compare candidate UUID fingerprints from trusted account
records with the receipt. Check the expected owner, exact UUID, creation window,
original or `-updated` name and isolation (no tag associations or drive mounts)
against the original run before considering separately authorized cleanup.
A name, marker or digest alone never establishes custody. Do not adopt listed
objects, rerun an ambiguous write or paste private evidence into CI or tickets.
If attribution is uncertain, leave the object untouched and escalate privately.
