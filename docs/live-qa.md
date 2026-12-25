# Reading the next QA gate

The automatic master workflow requires five SDK checks: profile, locations,
capabilities, usage and `virtual_routers.list`. The last calls
`cloudsigma.virtual_router.VirtualRouter.list({'limit': 1})` on
`/api/2.0/virtual_routers/` and requires a list of objects. Empty is valid.
A 404, malformed result or transport failure fails smoke. There is no fallback,
optional tunnel skip or request to the retired `/virtualrouters/` or `/tunnels/`
resources. This does not test router provisioning or IPsec actions.

After successful smoke the independent route probe requires HTTP 200 on the
API root, `capabilities/`, `cloud_status/` and `virtual_routers/?limit=1`.
It refuses redirects and verifies the raw router page has an `objects` array
of mappings and a `meta` mapping. Neither check follows pagination.

Inspect `smoke-<run_id>` for statuses and totals, and `route-probe-<run_id>`
for sanitized read evidence when the probe ran. A skipped probe is not a pass.
The entire read-only job gates the [owned tag and 1 GiB drive lifecycle](live-acceptance.md).
Verify `owned-resource-lifecycle-<run_id>` for both scenarios, including cleanup
and confirmed absence. Do not infer lifecycle coverage from successful reads.
Share only run references and sanitized statuses.

Require the [exact six-record success evidence](qa-receipts.md#required-public-success-evidence).
Public receipts use fingerprints, not raw resource UUIDs. Optional
[failure-only cleanup evidence](qa-receipts.md#failure-only-cleanup-evidence)
is diagnostic, never success or permission to retry. Keep the account on hold
until ambiguous outcomes are reconciled privately.

## Trusted job bindings

These are workflow definitions, not evidence of deployment, account identity
or live qualification. Follow the [staged cutover runbook](next-pr-gate.md#staged-credential-cutover-administrator-and-operator-runbook)
before use. Verify the intended exclusive account independently and resolve
any outstanding custody issue before admission or credential staging.

The `next-qa` environment supplies `NEXT_QA_USERNAME` and `NEXT_QA_PASSWORD`
as `CLOUDSIGMA_QA_USERNAME` and `CLOUDSIGMA_QA_PASSWORD` in provider steps only:

- `next-live.yml`: the fixed read in `probe`, not the candidate or reporters.
- `live-qa.yml`: smoke and route checks in `read-only-smoke`, then the
  `owned-resource-lifecycle` acceptance step.
- `next-extended.yml`: the selected check in `diagnostics`, never its dispatch
  metadata step. Only acknowledged manual writes also require the independent
  `NEXT_QA_ACCOUNT_UUID` pin as `CLOUDSIGMA_QA_ACCOUNT_UUID`.

Do not use repository credentials as fallback. Do not enable extended work
until the binding-only change has separately passed its trusted checks.
The [manual router comparison](router-fixture.md) is outside Actions and
requires separate custodian approval of an existing isolated no-cost fixture.

## Extended NEXT diagnostics

`next-extended.yml` is independent of the PR gate and the automatic tag/drive
workflow. Its configured triggers are Thursdays at 05:37 UTC and manual
`master` dispatch. Example only, after approval:

```sh
gh workflow run next-extended.yml --ref master -f scenario=reads -f acknowledge=false
```

Only `cloudsigma/pycloudsigma`, `refs/heads/master` and the trusted workflow
path are accepted. Before enabling, provision and verify the `next-qa`
environment with an exact **branch-only** master policy and distinct
`NEXT_QA_USERNAME` and `NEXT_QA_PASSWORD` environment secrets. There is no
fallback to repository `CLOUDSIGMA_QA_*` secrets. Check no organization or
repository secrets shadow **any** of the environment names and no admin bypass
is permitted; verify branch-only admission and denial before activation.
Lifecycle only: also require the independently verified environment secret
`NEXT_QA_ACCOUNT_UUID`, not an input. The scheduled/read-only path does not
need that secret, mutation approval or a GitHub metadata lookup. The sole
step with provider credentials uses the installed Python 3.12 wheel, fixed NEXT HTTPS origin, Basic
authentication, verified TLS, no proxies, redirects, cookies or retries, and
no user SDK configuration. It shares `next-qa-account` with queueing enabled;
do not cancel a run to replace it. No inputs are interpolated into shell code.

The weekly and default manual path is **GET only**: 14 direct/installed-SDK
pairs, at most 28 sends. It checks `/profile/`, `/logs/schema/`, summary pages
for `drives`, `servers`, `snapshots`, `locations` and `virtual_routers`
(`limit=1`, then `limit=1&offset=1`), and the modern router package catalogue
and schema. It checks wire response shape, SDK decoding against its own wire
response, returned offsets and page sizes, not just HTTP success. Empty pages
are valid. `values_equal` records equality separately because account state
can change between requests. Both schemas must match across the pair and
satisfy the reviewed method lists and field descriptors (including nested
fields, types and boolean flags). The audit schema remains checked against
`api_contract/sources/audit_logs.json`. The modern
`/virtual_routers/schema/` response uses a separate strict profile in the live
runner: exactly seven root keys, list methods `delete/get/post/put`, detail
methods `delete/get/put`, ordering `uuid/name`, four named nonempty-string
filters, and the exact 19 observed field descriptors. `configuration.fields`
must be empty. This profile is based on the sanitized public schema structure
and paired direct/installed-SDK observation recorded 2026-12-25 10:26 UTC; it
is not a runtime or configuration observation. The historical
`api_contract/sources/virtualrouters.json` schema block is unbound documentation
for retired `/virtualrouters/` routes and is not accepted for the modern route.
The generic historical checker remains for its existing direct tests. Audit
field *names* can legitimately describe errors. Error markers in result rows,
failed statuses and negative support flags do not count as successful reads.
Methods are validated as data, **not executed**. New projections require review.
Reject invalid UTF-8, duplicate keys, non-finite values, mixed error/success
and malformed singleton evidence before crediting a pass. The adapter bounds
responses, including redirects and errors, before SDK decoding (identity
encoding, 1 MiB plus one detection byte). The 18-second transport wall clock
is capped by the 180-second read budget; 4/10-second connect/read inactivity
timeouts still apply. No traversal of returned links, audit events, server detail or router
configuration. No isolated router has been established: the summary never
grants eligibility to read a singleton or provision anything.

Inspect the sanitized `pair` and `summary` receipts in the run or in
`next-extended-<run_id>-<run_attempt>` (14 days). A matching HTTP error,
including the previously observed paired `/logs/schema/` **500**, is a failed
check even with correct SDK exception mapping. A divergence, malformed reply,
transport failure or skipped check is not success. Authentication, redirect,
rate-limit and retry-after signals stop further calls. No individual result
proves sustained recovery or complete API coverage. This diagnostic workflow
must not be a required PR dependency. Optional [manual mutation scenarios and
operator recovery](live-acceptance.md#manual-only-server-and-snapshot-diagnostics)
require a fresh operator-only acknowledgement and are never scheduled.
Do not treat scheduling, an empty account, or an HTTP 200 alone as approval.

### Manual-only empty ACL lifecycle

The optional `acl` selection is not part of the schedule or default `reads`
path. It creates exactly one uniquely named ACL owned by the independently
pinned dedicated QA account, with `meta={}`, `grantees=[]`, `rules=[]` and
`tags=[]`. The runner accepts no ACL body, identity, target, grant or account
input. It requires a complete create acknowledgement and paired reads proving
the same UUID, owner and empty associations before a rename-only PUT and again
before one direct DELETE. It then requires fresh direct and installed-SDK
`notexist` 404s for that same UUID. Ambiguous writes, incomplete projections,
unexpected/positive associations or identity/owner conflicts freeze cleanup;
there is no name-based adoption, collection deletion or write replay.

A future live trial requires a separately reviewed trusted `master` revision,
exclusive dedicated-account custody, operator cleanup availability and explicit
single-scenario acknowledgement. Independently provision the environment-only
`NEXT_QA_ACCOUNT_UUID`; do not pass it as an input or derive it from the login.
Use the same operator, current ten-digit `authorized_at`, and first-attempt
metadata verification described in [manual-only diagnostics](live-acceptance.md#dispatch-and-limits).
Example only, not pre-authorization:

```sh
gh workflow run next-extended.yml --ref master -f scenario=acl -f acknowledge=true -f authorized_at="$(date -u +%s)"
```

Inspect the sanitized `create_intent`, acknowledgement fingerprint, rename,
cleanup and paired-absence receipts. If any expected marker is absent or
cleanup/response evidence is ambiguous, keep the account exclusive and pause
all further mutations. Do not retry or search/adopt by ACL name. Reconcile
privately using the acknowledged fingerprint, exact owner and associations;
without conclusive attribution, retain and escalate rather than delete. The
current implementation and synthetic tests do not qualify or authorize a live
trial.

### Manual disabled-scheduler diagnostic

[Disabled NEXT scheduler diagnostic](../.github/workflows/next-scheduler.yml)
is **manual only**, on protected `master`. It shares the `next-qa-account`
queue and operator, attempt, pinned account, dispatch age and transport
checks with the extended diagnostics. It has no schedule, endpoint, resource
or policy inputs. The normal 14-pair read plan is unchanged.

For an approved exclusive QA window, open that workflow in GitHub Actions.
Confirm that the queue and the dedicated account are idle, no other client
can create a drive, and you can resolve any incomplete cleanup. Select only
`master`, enter the current ten-digit UTC epoch in `authorized_at`, acknowledge
one policy, and dispatch **once**. The original run must be created within
60 seconds. The five-minute authorization includes the DELETE. Never rerun
an ambiguous write or a failed cleanup.

The SDK uses the documented [weekday local snapshot definition](https://docs.cloudsigma.com/en/latest/backup_schedulers_weekdays_3am_snapshot_policy.html)
with a random name, `is_enabled=false`, `is_default=false` and both
notification flags false. It never attaches a drive, enables a policy,
starts a backup, performs a retention action or changes any existing policy.
The retention rule is part of the disabled definition. Immediately before
**each** write, a fresh direct/SDK pair at `/drives/?limit=1&offset=0`
must show an empty page, exact integer zero total and no continuation.
The only allowed writes are a bare POST, a rename-only PUT and one DELETE.
Only this run’s acknowledged UUID qualifies. Paired reads must agree on
ownership and the disabled policy before each change. A documented default
initial window may be returned for this disabled local policy; any unreviewed
settings, links or other destinations stop the run.

Check the single `next-extended.jsonl` receipt in the `next-scheduler` artifact.
Require `profile_verified`, three `empty_inventory_verified` events, matching
creation and rename markers, `acknowledged`, `isolated`, `rename_verified`,
one DELETE returning 204, two typed 404s, `absence_confirmed` and a clean
summary with no pending resource. An unsafe inventory, ownership change,
missing response or cancellation stops subsequent writes, even cleanup.
Keep custody, inspect the account privately using the original receipt and
fingerprint, and escalate if attribution is incomplete. No bulk delete,
name-based adoption or replay. Synthetic tests do not establish provider
acceptance. The test may leave an inert policy for manual reconciliation.
