# Live acceptance

This post-merge workflow is separate from the [read-only PR gate](next-pr-gate.md).
Both serialize access to the QA account. Manual dispatch is restricted to `master`.

`ci/run_live_lifecycle.py` exercises create, read, update, read, delete and
confirmed absence through the installed `cloudsigma` SDK. It always targets
`https://next.cloudsigma.com/api/2.0/`. The default `tags` scenario creates one
unassociated tag; the optional `drive` scenario creates one empty 1 GiB disk,
waits for `unmounted`, renames it and removes it. Storage may incur small QA
account charges until deletion completes. Neither scenario attaches resources,
starts a VM or purchases a subscription.

## Manual-only server and snapshot diagnostics

### Testing a stopped server definition

To check a server definition without booting a VM, use a dedicated QA account
and coordinate exclusive access first. Earlier manual checks on NEXT were separate from this workflow.
The new [extended diagnostics](live-qa.md#extended-next-diagnostics)
are not automatic acceptance tests. The runner still needs trusted live
qualification. The examples below are not authorization to dispatch it.

- **Server:** the mapping passed to `Server.create()` contained a unique
  `name`, `cpu=1000` (MHz), `smp=1`, `mem=536870912` (512 MiB), `drives=[]`,
  `nics=[]` and the required `vnc_password`. Generate a fresh random password and
  keep it in memory only. Do not log requests or responses. Verify
  `status="stopped"`, `runtime=null` and both empty lists on readback. For a
  rename, send the full definition with only the name changed, including the
  same password. Never start the server, attach storage or add networking.
- **Storage:** test a local snapshot only on a new, empty, unmounted 1 GiB
  disk. Verify the snapshot's parent before renaming or deleting it. Confirm
  the snapshot is gone before rechecking and deleting the detached disk.
  Do not attach this disk to the server.

Apply the stricter [extended recovery rules](#recovery-for-extended-diagnostics)
even after a failed check. Before each edit or deletion, recheck the owner, acknowledged
UUID, expected name and isolation. Stop for manual review if any differ or
a write is ambiguous. Delete only the verified object, never recursively.
Confirm each deletion with HTTP 404 from both the SDK and a direct GET by UUID.

### Dispatch and limits

From a reviewed `master` revision, after confirming exclusive dedicated NEXT
access, authorization for possible charges and an operator available for
cleanup, the approved operator **rjcloudsigma** (GitHub ID `8023624`) may
select **one** manual dispatch (examples, not pre-approval). First independently
verify the intended dedicated QA account and provision its canonical lowercase
nonzero UUID privately as the `next-qa` **environment-only** secret
`NEXT_QA_ACCOUNT_UUID`. Do not derive it from the same login being tested,
pass it as an input or print it. Never assume the username alone is sufficient.

```sh
gh workflow run next-extended.yml --ref master -f scenario=server -f acknowledge=true -f authorized_at="$(date -u +%s)"
gh workflow run next-extended.yml --ref master -f scenario=snapshot -f acknowledge=true -f authorized_at="$(date -u +%s)"
```

These scenarios never run on schedule, push or PR. `acknowledge=true`
confirms exclusive custody, cleanup responsibility and possible charges for
one scenario. Set `authorized_at` to the current ten-digit UTC Unix time in
seconds immediately before dispatch. The original GitHub run must be created
within 0–60 seconds of that time. The runner checks the authenticated run's
ID, original actor and triggering actor (both login **and** numeric ID),
branch, workflow, exact revision, creation time and attempt 1 in a separate
metadata-only step (`actions: read`, no QA credentials). An unavailable or
inconsistent result fails closed. The authorization expires 300 seconds
after issuance, **including** queue, environment and setup delays; the provider
step rechecks it before starting and immediately before each POST or PUT.
Expiration only permits the existing bounded, freshly reverified cleanup of
already acknowledged resources. Never future-date the input. Reruns cannot
reuse authorization. Reconcile any previous run before obtaining a fresh
approval; do **not** dispatch again to recover a failed run.

`server` creates one stopped configuration and renames it; `snapshot` creates
one empty disk and one local snapshot, renaming only the snapshot. The snapshot
uses a bare `drive`, `meta`, `name` definition. Neither accepts a target ID,
parent, endpoint, definition or password from inputs. No boot, attachment,
subscription, router action, recursive deletion or remote snapshot. Storage
may remain billable until verified removal. An HTTP failure, even with a later
successful cleanup, fails the run.

The runner requires both direct and SDK `/profile/` UUIDs to match the
independent pin (`CLOUDSIGMA_QA_ACCOUNT_UUID` in the process) before any
mutation. The runner accepts a bare record or an envelope consisting **only**
of `objects` with exactly one record. Conflicting siblings, error envelopes,
duplicate keys, non-finite numbers, malformed UTF-8, SDK decoding disagreements
and conflicting nested ownership or parent evidence stop all later mutations,
**including cleanup**. Never treat a later clean reply as overriding a conflict.
A single create response with canonical nonzero UUID and exact fresh name
establishes custody, not authority to edit. Missing acknowledgement fields are
allowed; contradictory fields halt further writes. Before each edit or delete,
two fresh singleton reads must independently establish the acknowledged UUID,
expected name, matching owner, empty `grantees` and `tags` and isolation. Require
explicit empty server `pubkeys`, drives and NICs, null runtime and the specified
stopped definition; for disks require `mounted_on=[]`, disk media, exact size,
unmounted status and the expected `snapshots` list. A snapshot must be available
and reference the acknowledged disk. Recheck that disk before snapshot creation,
edit and deletion; while the snapshot exists it must be the only listed child.
Child owner, drive, name and relative resource URI must agree if supplied;
unknown child projections or additional nested associations are unsupported.
Absent optional fields such as `backup_scheduler` and `remote_snapshots` are
allowed; nonempty values block mutation. The required readback fields follow
public detail examples; projections missing ownership, isolation evidence or
parent linkage are **unsupported**, not permission to proceed. Earlier manual
results do not prove every location returns these fields.

Writes are single attempts. Each polling phase has up to six direct/SDK pairs
(two seconds between attempts); before a snapshot write each attempt also
checks the parent pair. At least 650 ms separates requests; connect/read
inactivity timeouts are 4/10 seconds. Stream at most 1 MiB per body, with
one overflow-detection byte. Limit each transport to 18 seconds wall time,
clipped to the remaining phase budget on the Linux runner. New work stops at
44 sends or 180 seconds; cleanup has a separate reserve up to a cumulative
96 sends or 480 seconds. The job has a 15-minute hard limit including setup.
Interrupts request cleanup, but forced termination or lost runners can leave resources behind.

### Recovery for extended diagnostics

Review the run log and `next-extended-<run_id>-<run_attempt>` JSONL artifact
(14 days). A flushed, synced `create_intent` records the fresh name before
POST. `acknowledged` records SHA-256 of the lowercase canonical UUID string
(ASCII, no newline), **not** the provider ID. An `unconfirmed_fingerprint`
is at most a recovery hint from an unambiguous wire identity when SDK
verification failed, **not** an acknowledgement or authority to mutate.
Malformed identities or ambiguous envelopes may leave only the intent.
`rename_intent` records the only
other permitted name. No VNC value, response, API ID or raw exception belongs
in the artifact or a ticket. A missing acknowledgement, incomplete run,
`manual_review_required` entries or missing `absence_confirmed` requires
operator reconciliation. Review `cleanup_errors` even if both GETs later
proved absence. Keep the account exclusive and pause new mutations until
reconciled. Do not rely on artifact upload after forced termination.

Inspect only the intended names in the dedicated account privately. Compare
acknowledged fingerprints locally, check ownership, isolation and parent links
again, and obtain explicit operator review for any ambiguity. A marker alone
never authorizes deletion. Without conclusive attribution, retain the object
and escalate. The runner never adopts a listed resource. It tries cleanup in
`finally` only after acknowledgement, and holds the disk on an unresolved
snapshot. Require separate direct and SDK singleton 404s for the snapshot,
then a fresh isolated disk with no children before deleting that disk; confirm
both 404s for each resource. Never retry an ambiguous write automatically.

For these extended scenarios a status alone is **not** proof. Each 404 must
independently contain one JSON `notexist` error (bare or singleton list,
optionally wrapped solely in `error` or `errors`), or the single `error`
string “Not found” with optional final period. Only string `error_message`
and string/null `error_point` may accompany `error_type`. The SDK must also
raise the matching client exception. Empty replies, opaque messages, extra
fields, nested or competing categories, `permission`, `backend` and a
404/200 disagreement all stop the run. Keep custody pending, including the
parent disk for an unresolved snapshot, and reconcile privately.

## Configuration

For automatic tag/drive acceptance, the `owned-resource-lifecycle` job uses
`next-qa`. Only its provider step maps `NEXT_QA_USERNAME` and `NEXT_QA_PASSWORD`
to the process keys `CLOUDSIGMA_QA_USERNAME` and `CLOUDSIGMA_QA_PASSWORD`,
after building and installing the exact commit's wheel. No repository fallback.
Check [job bindings and prerequisites](live-qa.md#trusted-job-bindings) and
confirm account custody before use. Additional process variables:

```text
CLOUDSIGMA_QA_ENDPOINT=https://next.cloudsigma.com/api/2.0/
CLOUDSIGMA_QA_ALLOW_MUTATIONS=true
CLOUDSIGMA_QA_SCENARIOS=tags,drive
```

Omit `CLOUDSIGMA_QA_SCENARIOS` to run only tags. Execute:

```sh
python -I -B ci/run_live_lifecycle.py
```

Run this only on trusted merged commits or manual dispatch of reviewed `master`.
Do not expose QA secrets to fork pull requests. Use a CI timeout that leaves
room for cleanup and avoid cancelling an active lifecycle job to replace it
with a newer commit. Pin action revisions and install dependencies from the
repository's existing hash locks.


### Tag-only absence contrast (additional strict requirement)

For tags only, NEXT may return an empty HTML-typed 404 instead of a JSON
missing-object response. That is also consistent with a route or visibility
failure. It is **not sufficient** for absence. The CLI can corroborate this
one projection with up to eight additional read-only GETs, never an extra
write. It requires a known owner, completed rename, consistent provider
version and fresh request IDs. Before the final ownership GET it reads
`profile/` and `tags/?limit=100` directly, then again via the installed SDK.
Only after a validated DELETE and a qualifying SDK 404 does it repeat the
paired reads. See [the exact contrast rules](qa-receipts.md#tag-only-absence-contrast).
Each extra GET uses a fresh session, the same Basic login, fixed NEXT URL,
verified TLS, identity encoding, no environment, cookies, redirects or retries,
and the same byte and timeout bounds. Inventory is held in memory only.
A positive JSON response can use a checked length or a single strictly
bounded HTTP/1.1 chunked stream. Only a valid `Vary` field-name list can
span multiple header lines. Neither exception substitutes for a matching
principal, complete inventory, empty 204 or explicit zero-length HTML 404.

Missing, incomplete or unavailable pre-delete summaries disable this
compatibility check; they do not cancel ordinary cleanup authorized by a
fresh matching detail. A conflicting principal, owner, target name or
association blocks mutation. No inventory can authorize cleanup by itself.
Do not retry to compensate for an inconclusive result.

POST, PUT and DELETE are issued at most once per scenario. Only GET is polled,
with at most eight attempts per phase and two seconds between attempts. Requests
use explicit connect/read timeouts, not a total wall-clock deadline. Acceptance
requires an empty HTTP 204 for DELETE followed by a singleton GET returning
an unambiguous 404. After acknowledgement, `finally` attempts cleanup even on
ordinary failures, but contradictory ownership, isolation or wire evidence
blocks further mutation. A termination signal requests cleanup; runner loss,
forced termination and uncertain write outcomes can still leave resources.

## Ownership and cleanup

These rules describe automatic tag/drive acceptance. They do not replace the
stricter paired absence checks for manual server and snapshot diagnostics.

Each scenario assigns a random `pycloudsigma-qa-<32 lowercase hex digits>` name.
A canonical UUID and that exact name in the create acknowledgement give a
private recovery reference, not permission to mutate. Before SDK unwrapping,
the CLI checks bounded responses (at most 1 MiB, identity encoding), strict
UTF-8 JSON for records and a single unambiguous result. It expects 201 for
create and 200 for detail and update. Each update and delete requires a fresh
read of the same UUID and an expected invocation name. Tags must have empty
`resources`; drives must be unmounted 1 GiB disks with empty `mounted_on`.
Supplied owner and resource links must match the expected API paths. Owner
presence and identity must stay consistent for that object; all supplied
owners must agree across scenarios. Consistently omitted owners are allowed,
so this is **not** proof of the intended account. Independently confirm the
exclusive QA account before starting.

Drive edits send the documented mutable definition (`name`, `media`, and
`size`) together. The next provider rejects a name-only drive PUT with HTTP
400 even though the prose describes name as independently editable.
There is no list-and-adopt or account-wide cleanup path.

POST, PUT and DELETE are issued at most once per scenario. Only GET is polled,
with at most eight attempts per phase and two seconds between attempts. Requests
use explicit connect/read timeouts, not a total wall-clock deadline. Acceptance
requires an empty HTTP 204 for DELETE followed by a singleton GET returning
an unambiguous 404. After acknowledgement, `finally` attempts cleanup even on
ordinary failures, but contradictory ownership, isolation or wire evidence
blocks further mutation. A termination signal requests cleanup; runner loss,
forced termination and uncertain write outcomes can still leave resources.

The CLI flushes its generated run name before POST. After acknowledgement and
on completion it emits **a SHA-256 fingerprint, not the resource UUID**. A 404
before DELETE is reported as `absent` and fails acceptance; it is not proof of
a deletion. Ambiguous creates and cleanup errors require manual review. Do not
retry a write or adopt by name. Preserve receipts on failure and reconcile
privately using the [artifact checks and recovery procedure](qa-receipts.md).

Success still requires [exactly two complete triplets](qa-receipts.md#required-public-success-evidence).
A failed final record may add [failure-only cleanup evidence](qa-receipts.md#failure-only-cleanup-evidence)
with the last phase, reason and any observed status. SDK intent does not prove
dispatch. Neither an observed response nor a missing marker proves deletion.

The old `src/testing/acceptance` discovery is not used: its tag fixture deletes
all account tags, and other historical fixtures create unrelated resources.

## Contract sources and coverage

- [Tags](https://docs.cloudsigma.com/en/latest/tags.html): create with `name`,
  edit using `name` and `resources`, and delete with HTTP 204 acknowledgement.
- [Drives](https://docs.cloudsigma.com/en/latest/drives.html): documented
  1 GiB disk creation payload, editable name, asynchronous creation and deletion.

These are two live lifecycle scenarios, not complete API certification. Expand
with separate scenarios tied to the maintained contract matrix, each declaring
its required capabilities, bounded resource cost, ownership evidence, success
assertions and cleanup. Unsupported location features stay explicit gaps.

### Rejected response evidence

For the bounded extended runner, a failed capture emits a sanitized
`capture_rejected` event immediately before the unchanged `no_response` event.
It reports only a fixed capture stage, an actual integer HTTP status when the
response object supplied one (otherwise `null`), an allowlisted kind/method,
and the SDK boolean. `pre_transport`/`transport` distinguish guard rejection
from transport failure; response-received stages distinguish a status-bearing
response that could not pass framing, UTF-8, MIME or JSON/absence-shape checks.
This is diagnostic evidence only: a rejected response is never absence, never
permits a later write, and never makes a run successful. Existing `no_response`,
cleanup failure and manual-review behavior remains fail-closed. In particular,
empty HTML 404s and ambiguous/mixed error documents do not qualify as absence.
Do not infer provider or tag-specific behavior from a stage alone; the historical
incident's provider reason remains unknown. Recovery still requires the existing
exclusive-custody and independent reconciliation rules above; diagnostics do
not authorize a retry, adoption, or additional read/write.
