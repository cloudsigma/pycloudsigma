# NEXT pre-merge qualification

Require **both** `next/live-read` (commit status on the PR **head**) and
`NEXT candidate contract` (Actions check), in addition to the existing offline,
analysis and review requirements. Installing YAML does **not** enable branch
protection. Do not merge on a green banner alone. See the rollout below.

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
Read-only commands (`PR` is the reviewed number; inspect returned attempt jobs
for both run IDs using `RUN` and `ATTEMPT`):

```sh
R=cloudsigma/pycloudsigma
H=$(gh api "repos/$R/pulls/$PR" --jq '.head.sha')
gh api "repos/$R/commits/$H/statuses?per_page=100" --jq '[.[]|select((.context|ascii_downcase)=="next/live-read")][0] | {id,state,created_at,description,target_url,creator:(.creator|{login,id,type})}'
gh api "repos/$R/actions/workflows/next-candidate.yml/runs?event=pull_request&head_sha=$H&per_page=100" --jq '.workflow_runs[]|[.display_title,.run_number,.id,.run_attempt,.status,.conclusion,.run_started_at,.updated_at]'
SINCE=$(date -u -d '66 days ago' +%F) # GNU date
gh api --paginate "repos/$R/actions/workflows/next-live.yml/runs?event=workflow_run&created=%3E%3D$SINCE&per_page=100&exclude_pull_requests=true" --jq '.workflow_runs[]|[.display_title,.run_number,.id,.run_attempt,.status,.conclusion,.run_started_at,.updated_at]'
gh api "repos/$R/actions/runs/$RUN" --jq '[.display_title,.run_number,.id,.run_attempt,.status,.conclusion,.run_started_at,.updated_at]'
gh api "repos/$R/actions/runs/$RUN/attempts/$ATTEMPT/jobs" --jq '.jobs[]|[.name,.head_sha,.conclusion,[.steps[]|[.name,.conclusion]]]'
gh pr checks "$PR" -R "$R"
```

Trusted reads and [post-merge acceptance](live-acceptance.md) share one
non-cancelling [queue](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
(`queue: max`, 100 pending). Monitor volume; pause admission on sustained
pressure. Coordinate any manual account use separately. Never interrupt an
active owned-resource lifecycle. Verify tag and drive cleanup and absence
before releasing the account. Only trusted `master` runs may dispatch live QA.

## Installation and enforcement plan

1. **Bootstrap only:** the predecessor `b7dccc4820ee541dce5a7e48c5b0b53117da9fa0`
   does not contain the downstream workflow. The first PR's normal candidate
   check is **synthetic only**. Do not require a nonexistent status, self-post
   a green or interpret candidate success as empirical success. Independently
   review the exact head and privileged code. An authorized operator must lock
   the QA slot and run an
   external, independently trusted read-only harness **outside** the candidate
   checkout/venv. Pin the five recipes above in that harness, not by importing
   candidate files. Verify PR/base/head before and after, compare the finite
   results to the independently run exact-head synthetic wheel test, retain
   only time, revisions, version and pass/fail. No PR code, PR dependencies or
   build artifacts on the credentialed host. Require this proof and existing
   gates before a guarded merge. Requalify on changes. Confirm automatic
   post-merge acceptance and cleanup.
2. **Protect credentials before trusting same-repo writers.** A modified
   same-repo workflow can reference repository-wide secrets regardless of
   step scoping. Limit write access and review every workflow, CI helper and
   build change. With administrator approval create a protected environment
   limited to the *branch* `master` (no tags, PR refs or wildcards), verify
   the actual default ref, stage the same secret names there, bind **only**
   `probe` and the two post-merge QA jobs in a reviewed change, verify access
   and deny PR refs, then remove repository copies and rotate. Prefer a
   dedicated least-privilege read account when available. No bot secret copies.
   This patch does not configure environments, secrets, protections or Apps.
3. **Real canary:** after installation, open a useful second PR, without
   changing the recipe. First prove a deliberate SDK query mismatch fails
   the candidate, blocks the reads and yields no live success. Then fix
   it on a new head. Verify pending → success and
   attempt links, provider-error blocking in an isolated rehearsal, stale-head
   and re-run rejection (including lower-number cancellations), full replay on title-only edit, retarget, draft,
   [fork approval](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/approve-runs-from-forks)
   and [Dependabot](https://docs.github.com/en/code-security/reference/supply-chain-security/troubleshoot-dependabot/dependabot-on-actions)
   behavior. Confirm effective API permissions and status creator; do not
   assume bot-initiated runs receive secrets or write access. Never copy QA
   secrets to Dependabot, loosen policies or execute PR code in the trusted job, even after approval.
   Check both head and synthetic merge SHA and the actual merge box; GitHub
   can prefer test-merge results. If binding fails, block rollout and fix the
   binding, not the test. Do not enable a merge queue without `merge_group`.
4. **Only after proof and authorization:** protect `master`, require PRs,
   strict up-to-date branches, review of sensitive files, no bypass, the
   existing gates plus both names above. Verify a negative and a positive
   merge decision and pin observed source Apps where supported. A shared
   Actions author is not a workflow identity; malicious writers can imitate
   a context or skip a job. Use an independently administered gate App or
   enforced trusted workflow and a freshness-aware merge controller for
   adversarial writers. Until that is proved, retain the manual evidence
   check above. Roll back by halting merges and reverting by reviewed PR,
   not by bypassing checks or disclosing secrets.

References: [target security](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target),
[commit statuses](https://docs.github.com/en/rest/commits/statuses),
[required checks](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/troubleshooting-required-status-checks).
