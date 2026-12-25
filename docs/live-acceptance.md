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

## Testing a stopped server definition

To check a server definition without booting a VM, use a dedicated QA account
and coordinate exclusive access first. The following checks were verified
separately on NEXT. **Server and snapshot tests are not CI scenarios.**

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

Apply the [ownership and cleanup rules](#ownership-and-cleanup) even after a
failed check. Before each edit or deletion, recheck the owner, acknowledged
UUID, expected name and isolation. Stop for manual review if any differ or
a write is ambiguous. Delete only the verified object, never recursively.
Confirm each deletion with HTTP 404 from both the SDK and a direct GET by UUID.

## Configuration

The runner reads `CLOUDSIGMA_QA_USERNAME` and `CLOUDSIGMA_QA_PASSWORD` from
its process environment. These are input names, not a requirement to use
repository-scoped secrets. Inject credentials only into the acceptance step
after building and installing the exact commit's wheel. Required variables:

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

## Ownership and cleanup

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

The CLI flushes its generated run name before POST. After acknowledgement and
on completion it emits **a SHA-256 fingerprint, not the resource UUID**. A 404
before DELETE is reported as `absent` and fails acceptance; it is not proof of
a deletion. Ambiguous creates and cleanup errors require manual review. Do not
retry a write or adopt by name. Preserve receipts on failure and reconcile
privately using the [artifact checks and recovery procedure](qa-receipts.md).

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
