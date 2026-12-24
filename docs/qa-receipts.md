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
  integer `elapsed_ms`, boolean `location_present` and `shape`. Shape is `{}`
  for non-JSON, `{"json":"invalid"}` on decode failure, or `type` (`dict`,
  `list`, `str`, `int`, `float`, `bool`, `NoneType`) with a nonnegative integer
  `key_count` for dictionaries or `count` for lists only. Shape is diagnostic;
  the router check also validates the raw collection in memory. No header
  values, request IDs, arbitrary endpoints or response bodies are public.
- `owned-resource-lifecycle-<run_id>` → `lifecycle.jsonl`: exactly **six**
  records in order, one triplet for `tags`, then one for `drive`. Every record
  has `scenario` and `run_name`. Require the same name within a triplet,
  full match `pycloudsigma-qa-[0-9a-f]{32}`, distinct across scenarios. The
  only additional fields allowed in each successive record are:

  1. `phase: "create_attempt"` (flushed before POST; no fingerprint).
  2. `phase: "create_acknowledged"` and `resource_sha256` (full match
     `[0-9a-f]{64}`).
  3. The identical `resource_sha256`, `status: "passed"`, `checks` exactly
     `["create","read_created","update","read_updated","delete_and_confirm_absence"]`
     and `cleanup` exactly `{"status":"deleted","absence_confirmed":true}`.

  Require distinct fingerprints across the two scenarios. The deletion check
  means an ownership read, **one** SDK DELETE that returned normally and a
  subsequent singleton GET returning HTTP 404. `absent` on the pre-DELETE
  GET is an idempotent cleanup result, not a successful CRUD test. It fails
  the scenario without issuing DELETE or starting the next scenario. A failed
  earlier operation remains a failure even if cleanup later succeeded.

## Private reconciliation after failure

`resource_sha256` is lowercase hex SHA-256 of the acknowledged canonical
lowercase hyphenated UUID's **ASCII bytes**, with no newline, prefix or salt.
The acknowledgement and final result carry it even if a later operation fails.
An ambiguous create has no acknowledged fingerprint. The CLI does not expose
raw IDs; `run_scenario` results and its programmatic callback still contain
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
