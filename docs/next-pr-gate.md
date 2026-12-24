# NEXT pre-merge qualification

The [master ruleset](https://github.com/cloudsigma/pycloudsigma/rules/30438214)
requires a pull request, an up-to-date branch and **both** of these results:

- `NEXT candidate contract` — check from GitHub Actions (App `15368`).
- `next/live-read` — commit status on the exact PR **head**, matched by name
  only. Another authorized status writer could supply the same name.

The rule targets only `master`, has no bypass actors and requires zero
approvals. Still review changes and check offline tests and analysis before
merging. GitHub does not enforce the 30-minute evidence limit or prove which
workflow produced a green result. Verify the pair below.

## What the pair establishes

- The ordinary `pull_request` workflow runs on open, synchronize, reopen and
  **every edit** targeting `master`, drafts included. Edits requalify instead
  of creating skipped successes. `NEXT candidate contract` always checks out
  and verifies the exact PR head with only `contents: read`, no persisted token,
  QA secrets or OIDC. It builds from the sdist and exercises the installed
  wheel out of tree against synthetic `next-read-v1`. It neither calls NEXT
  nor waits for live evidence. **Candidate success is not live success.**
- Only after completion does `next-live.yml` run via
  [workflow_run](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run)
  on default `master`. Do not relax the public-repo
  [target event restriction](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target#default-policy-for-pull_request_target).
  The new workflow is privileged; three fresh hosted Ubuntu runners load only
  `ci/next_{status,contract,probe}.py` at that immutable master SHA via the
  GitHub contents API. No checkout, dependencies, cache, PR artifacts, outputs,
  event data in shell syntax or candidate callbacks. The two reporters get
  `statuses: write` but no QA secrets. The middle job has only read permissions;
  only its fixed network step gets `CLOUDSIGMA_QA_USERNAME` and
  `CLOUDSIGMA_QA_PASSWORD`, not a GitHub token in its environment. Never use
  the privileged job names as required checks; they run on the default SHA.
- `next-read-v1` means **all five** authenticated HTTPS GETs below returned
  200 JSON with the indicated minimum structure. No partial credit. The
  fixed origin is `https://next.cloudsigma.com/api/2.0/`. Profile must succeed
  first. One call per path, one-second spacing, no redirects, proxies, cookies,
  retries, pagination or writes; 12-second socket timeout, 1 MiB per response,
  two-minute step limit. Stop on rate-limit exhaustion or `Retry-After`.
  Output: static route/result labels and version, never headers, exception
  text, request IDs, resource identifiers, counts or response bodies.

| Path and query | Contract | Installed SDK |
|---|---|---|
| `profile/` | object with nonempty string email | `Profile.get` |
| `virtual_routers/?limit=1` | page | `VirtualRouter.list` |
| `capabilities/?limit=1` | object with structured drives, hosts or currencies | `Capabilities.list` |
| `locations/?limit=1` | page | `Locations.list` |
| `usage/?limit=1` | page | `Usage.list` |

A page has a `meta` object and an `objects` array with zero or one nonempty
object. No legacy routers. A shape mismatch is a failure to investigate,
not evidence the SDK or the provider alone is at fault. Version the contract
when changing it; roll out support for the next version before requiring it.

A synthetic adapter checks method, path, query, synthetic Basic authorization,
request count, decoding, empty and populated pages and 401/403/429/503 errors.
Only the **finite version** is shared, never records or artifacts. This is not
a live authenticated run of untrusted SDK code. Reproduce the synthetic part
after the locked install and wheel build in [packaging](packaging.md):

```sh
CLOUDSIGMA_CONFIG=/dev/null python -I -B ci/next_candidate.py next-read-v1
python -I -B ci/run_offline.py
python -I -B ci/run_extended.py
```

## Evidence and failure handling

The trusted control plane compares GitHub event and API metadata for repository
`10505964`, path and active workflow ID (`466967392` for the candidate), PR
trigger, actors, branch/repository IDs, run and attempt. It requires one open
PR at the captured head, the current master base and matching run links.
Empty links are accepted only for forks, with independent
[commit association](https://docs.github.com/en/rest/commits/commits#list-pull-requests-associated-with-a-commit)
and direct PR lookup. Run titles are assertions to verify, not authority.
Only the highest-numbered candidate and matching live runs can qualify.
A rerun keeps its number. For **both** histories every earlier same-head run
must be completed with a conclusion, and its latest attempt must satisfy
`run_started_at <= updated_at < qualifying run_started_at`. Ties, overlaps,
queued reruns and later lower-number attempts (even cancelled or failed) block.
For every matching live run, the list and individual run detail must agree on
identity, attempt, start, status and conclusion, plus update time for prior
runs. If blocked, let attempts settle and rerun the latest candidate in full.
Update the branch and requalify if the base changes.

The live SHA is **master**, not the PR head. Scan the complete live workflow
list from the UTC date 66 days ago, covering the documented
[30-day rerun window](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-workflow-runs/re-running-workflows-and-jobs)
plus [35-day workflow lifetime](https://docs.github.com/en/actions/reference/limits)
and margin. List `created_at` stays at original creation, not rerun start.
Fetch pages of 100, rejecting count drift, short pages, duplicate IDs/numbers,
malformed titles or the [1,000-result search cap](https://docs.github.com/en/rest/actions/workflow-runs).
More than 100 **same-head** live or candidate runs block. Monitor counts, API
budget and timeouts: at cap halt merges and review a narrower partitioned
lookup, never truncate history. Revisit these bounds if GitHub limits change.
Do not delete history: list/detail reads are not snapshots, and deleted runs,
eventual consistency or intervening writes cannot be reliably detected.

1. Post `pending` to the exact **head**, including on a failed candidate with
   valid binding. A new candidate, including a same-SHA edit or re-run, must
   earn its own proof. The description binds `next-read-v1`, PR and both
   run IDs/attempts; the URL links directly to the trusted attempt.
2. Before the five reads and again for success, require a successful completed
   candidate, exactly one successful [attempt job](https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run-attempt)
   and all required steps successful in order. No skips or neutral results.
   Compare **tree metadata only**: the candidate workflow, replay driver and
   contract blob IDs must match master. Changes to the recipe need separate
   trusted review and independent qualification, not a version string alone.
3. Finalize only against this attempt's verified pending status. Failure of the
   replay, credentials or reads is not a pass. Verify receipt, creator (expected
   `github-actions[bot]`, user ID `41898282`, **not** an App ID) and most recent
   status, revalidate after success and try to revoke our own green if stale.
   A malformed success receipt still enters reconciliation. Only an explicit
   positive receipt ID and independently verified **latest** fresh success
   with that exact ID, bot identity, context, PR, both attempts and URL allow
   a best-effort failure POST. Conflicting identity fields, missing ID, lost
   response, unreadable history or a superseding status forbid that write.
   Static error stages contain no API bodies; an unconfirmed revocation needs
   manual reconciliation, not a blind retry. Missing permissions, uncertain
   writes or cancellation must block. Re-run
   **all** jobs on the latest candidate if needed, not just failed live jobs.

GitHub statuses are shared by SHA and do not expire. There is no atomic
compare-and-set. An old green can remain while a new attempt is queued, if
pending fails or if the final writer is interrupted after POST. **At merge**,
independently require the newest successful candidate and live attempts for
this exact PR/base/head, all jobs and steps successful, and matching latest
status. Inspect lower-number attempts, timestamps and cancellations too, not
just the maximum run number. Confirm the actual creator ID, login and Bot type
and compare the receipt ID with the latest row if available. Check freshness
(30 minutes from candidate attempt start, completed
job and status), including on reopens, same-SHA edits and reruns. Block on
conflicts, cancellation, missing approval, missing trigger, stale or ambiguous
results. Never substitute a label, manual green or privileged PR dispatch.

### Mandatory read-only integration preflight

Use an independently reviewed **trusted** copy of `ci/next_freshness.py`,
`ci/next_status.py` and `ci/next_contract.py` together at one immutable
revision (normally protected `master`). Bootstrap the first integration
from a separately reviewed, pinned operator checkout, **never** the PR tree,
its environment, artifacts or build host. Use a clean host, synchronized UTC,
system Python 3.10+ and no QA credentials. Public metadata needs no PAT:
the command below clears the environment, so there is **no Authorization
header**. Budget both sweeps against the shared anonymous API quota. HTTP
errors, rate limits, stale server time and unreadable evidence block; never
shorten the history or skip a pass. If blocked, wait for quota and obtain
fresh evidence, or use the trusted manual job below once it is available.
Never give a PAT or other credentials to candidate code. Set
`TRUSTED` to that checkout's absolute path and `PR`, `HEAD_SHA`, `BASE_SHA`
to the independently reviewed PR number and full lowercase revisions, not
values obtained from candidate code. For the coordinator's own integration:

```sh
cd / && env -i PATH=/usr/bin:/bin timeout 180 /usr/bin/python3 -I -S -B "$TRUSTED/ci/next_freshness.py" \
  "$PR" "$HEAD_SHA" "$BASE_SHA" rjcloudsigma
```

**Nonzero or timeout means stop.** Do not substitute a human green or an
old receipt. This is deliberately narrower than the publishing workflow:
only a clean, non-draft, same-repository PR with one expected operator as
PR author, head author/committer, original actor and triggering actor on
both latest attempts.
The operator must match both the reviewed login `rjcloudsigma` and the
independently pinned numeric GitHub account ID `8023624`, not just consistent
values from the API. Forks, bots, different rerunners,
changed runner step names or missing evidence require separate trusted
review, not weaker checks. No PR checkout or code fetch, log download,
GraphQL, POST, status write, dispatch or merge. The CLI uses only fixed-host
REST GETs and returns a static failure message rather than API content.

Two passes must agree on the selected evidence. Each checks the exact open
PR, unique association, master ref, synthetic merge parents and tree equality,
active pinned workflows, recipe blobs and both histories (including detail
checks for **all** matching runs). A completed earlier cancellation is only
historical if strictly before the newest attempt. Partial retries cannot
borrow jobs or receipts from earlier attempts. Require exactly the observed
candidate and begin → probe → finish job/step sequences, including setup and
post steps, all successful with ordered timestamps inside the run windows.
The latest matching success and preceding pending must bind the same PR and
attempts, bot and URL, inside the respective reporter steps; confirm the
combined status and exact candidate job/check ID, URL and Actions App.
Conflicting contexts, non-successful latest head checks, test-merge contexts,
incomplete listings or ≥100 status rows/checks block. GitHub HTTP Date must
be within 30 seconds of local UTC. Future completions fail. The CLI prints
expiry (candidate attempt start + 30 minutes) and a **stop-before** deadline
30 seconds earlier for clock uncertainty; time spent reading counts.

Run immediately before a separately authorized head-SHA-guarded merge and
finish before **stop-before**. Recheck on any delay, edit, status change or
retry. Independently verify review/approvals, expected full check roster,
branch policy and merge box, operator and commit provenance, probe labels and
cleanup as applicable. This preflight adds an operator control, **not** a
new required GitHub context. Plain GitHub merges can bypass the time policy;
no atomic read-and-merge or protection against hidden/deleted history, stale
API caches, malicious writers or last-second changes is claimed.

Supplemental read-only commands (`PR` is the reviewed number; inspect returned
attempt jobs for both run IDs using `RUN` and `ATTEMPT`):

```sh
R=cloudsigma/pycloudsigma
H=$(gh api "repos/$R/pulls/$PR" --jq '.head.sha')
gh api "repos/$R/commits/$H/statuses?per_page=100" --jq '[.[]|select((.context|ascii_downcase)=="next/live-read")][0] | {id,state,created_at,description,target_url,creator:(.creator|{login,id,type})}'
gh api "repos/$R/actions/workflows/next-candidate.yml/runs?event=pull_request&head_sha=$H&per_page=100" --jq '.workflow_runs[]|[.display_title,.run_number,.id,.run_attempt,.status,.conclusion,.run_started_at,.updated_at]'
SINCE=$(date -u -d '66 days ago' +%F) # GNU date
gh api --paginate "repos/$R/actions/workflows/next-live.yml/runs?event=workflow_run&created=%3E%3D$SINCE&per_page=100&exclude_pull_requests=true" --jq '.workflow_runs[]|[.display_title,.run_number,.id,.run_attempt,.status,.conclusion,.run_started_at,.updated_at]'
gh api "repos/$R/actions/runs/$RUN" --jq '[.display_title,.run_number,.id,.run_attempt,.status,.conclusion,.run_started_at,.updated_at]'
gh api "repos/$R/actions/runs/$RUN/attempts/$ATTEMPT/jobs" --jq '.jobs[]|[.name,.head_sha,.conclusion,[.steps[]|[.name,.conclusion]]]'
gh pr checks "$PR" -R "$R" --required
gh pr checks "$PR" -R "$R"
```

Trusted reads and [post-merge acceptance](live-acceptance.md) share one
non-cancelling [queue](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
(`queue: max`, 100 pending). Monitor volume; pause admission on sustained
pressure. Coordinate any manual account use separately. Never interrupt an
active owned-resource lifecycle. Verify tag and drive cleanup and absence
before releasing the account. Only trusted `master` runs may dispatch live QA.

## If a required result is missing, stale or failed

1. Check the current head, base and Actions tab. If `master` advanced, update
   the branch and qualify the new head. Resolve conflicts or missing run
   approvals. A missing status may not appear in `gh pr checks --required`;
   compare against **both** names above.
2. Inspect the candidate build and replay first. Fix failures on a new head.
   For a green candidate, follow the matching `workflow_run` on `master`,
   including queue state, binding checks, probe and final reporter. Check the
   status history on the PR head, not the privileged jobs on `master`.
3. Wait for active attempts to settle. Escalate permission, provider or
   receipt problems to a maintainer. After resolution, rerun **all** jobs of
   the latest candidate for fresh evidence. Halt merges if binding remains
   unclear; never bypass the rule or post a replacement status.

## Trust boundaries

Fork and Dependabot behavior is unproven. Do not assume approval grants
secret access or write permissions. Never copy QA secrets to bots or run PR
code in a privileged job. Do not enable a merge queue without `merge_group`.

### Manual master admission and optional verification

After trusted landing, dispatch [Manual NEXT preflight](../.github/workflows/next-preflight.yml)
only on protected `master`. Leave all three fields blank for admission alone.
Confirm the exact master revision and that **admission actually ran** in
`next-qa` and succeeded; a skipped job is not proof. It only prints a fixed
message, requests no token permissions, checks out nothing and uses no secrets.
This tests admission, not the provider, denial policy, or credential validity.

For a separately reviewed open PR, give all three inputs: number, full head
SHA and full current master SHA. Any input requests a second job; partial or
invalid inputs cannot pass verification. Require **verify** to run and pass.
It runs outside the environment with only five read permissions
(Actions, checks, contents, pull requests and statuses), using `GITHUB_TOKEN`
as `GH_TOKEN`. Only the fixed helper files at the dispatch's immutable master
SHA are checked out, never a revision selected by inputs. The job passes
inputs as quoted data, not shell syntax. It runs the same preflight, not a
status publisher, merge action or substitute for reviewing the protected PR.
No automated dispatch, provider access or credential provisioning is added.

### Staged credential cutover (administrator and operator runbook)

A same-repo writer can reference repository secrets regardless of existing
step scoping. Restrict writers and review all workflow, CI and build changes.
Environment branch policy is **not** a workflow allowlist: any trusted master
workflow could request that environment. This plan does not assert deployment.

1. With administrator approval, create an **empty** `next-qa` environment.
   Verify the actual default branch and read back custom deployment policy:
   exact branch `master` only, no tags, PR refs, wildcard or bypass. Verify
   any controls unavailable via API in the admin UI; unresolved means hold.
   Prove non-master denial with a no-secret, non-PR disposable branch check,
   and prove trusted master admission with a separately reviewed no-secret
   canary. Never add a failing denial job to a real PR, use the required
   check names for a canary, or expose QA credentials to prove denial.
2. Verify **no** repository or inherited organization secrets use the new
   names. Stage only environment `NEXT_QA_USERNAME` and `NEXT_QA_PASSWORD`
   from the approved source, preserving exact values. No readback, echo,
   hash, alias, fallback or credential-bearing canary. Keep the old
   repository copies unchanged during validation; they are still a risk.
3. Land the environment-only binding change separately after the above.
   It maps those two distinct names to the existing `CLOUDSIGMA_QA_*`
   process keys only at the probe and authenticated post-merge smoke/route
   and owned CRUD steps. Neither reporter nor candidate receives access.
   The binding PR's live check runs from **old master**, not its proposed
   workflow. Do not mistake that green for proof. Drain prior runs first;
   avoid simultaneous integration PRs, duplicate contexts and stale bases.
4. On the new master verify environment admission, authenticated smoke,
   route results, owned lifecycle receipts and confirmed absence after
   cleanup. Then qualify a separately reviewed ordinary PR on that base:
   verify environment admission for `probe`, five successful read labels,
   correct reporters and fresh status using the preflight. Verify denial
   remains effective. Keep the QA queue serialized throughout; never cancel
   active cleanup. A blocked probe blocks merges; do not bypass the rule.
5. On error freeze admission, reconcile any live resources, repair the
   environment through its administrator and requalify in full. If necessary
   and separately approved while old copies remain, revert only the binding
   commit through a protected PR after restoring a working trusted gate.
   This temporarily restores repository scope; never add automatic fallback.
   After successful proofs and inventory of all consumers, obtain **explicit
   human approval** for destructive retirement of old repository copies and
   any rotation. Verify removal and repeat positive checks. Prefer separate
   least-privilege read credentials when available; no bot copies.

Actions identity alone cannot prevent a malicious writer from imitating a
check or skipping work. For adversarial writers, use an independently managed
gate App or enforced trusted workflow and a freshness-aware merge controller.

References: [target security](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target),
[commit statuses](https://docs.github.com/en/rest/commits/statuses),
[required checks](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/troubleshooting-required-status-checks).
