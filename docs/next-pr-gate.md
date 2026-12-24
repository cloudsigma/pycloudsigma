# NEXT pre-merge qualification

Require **both** `next/live-read` (commit status on the PR **head**) and
`NEXT candidate contract` (Actions check), in addition to the existing offline,
analysis and review requirements. Installing YAML does **not** enable branch
protection. Do not merge on a green banner alone. See the rollout below.

## What the pair establishes

- On open, synchronize, reopen and retarget to `master`, including drafts,
  `next-live.yml` runs via `pull_request_target` on hosted Ubuntu. Three fresh
  runners use only the default-branch SHA, a pinned checkout with no persisted
  credentials, and Python's standard library. No PR checkout, package install,
  PR data as shell syntax, artifact, cache or candidate callback. The reporter
  jobs get status write but no QA secrets. The intervening job has read-only
  permissions; only the network step receives `CLOUDSIGMA_QA_USERNAME` and
  `CLOUDSIGMA_QA_PASSWORD`. Keep secrets out of status descriptions and logs.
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

- The independent `pull_request` workflow checks out and verifies the exact
  head, with read-only GitHub permissions and no QA credentials or OIDC. It
  waits up to 60 polls (12-minute step cap) for a successful trusted run and
  matching fresh Actions-bot status, then builds from the sdist and exercises
  the installed wheel out of tree. A synthetic adapter checks method, path,
  query, synthetic Basic authorization, request count, decoding, empty and
  populated pages and 401/403/429/503 errors. Only the **finite version** is
  shared, never records or artifacts. This is not a live authenticated run of
  untrusted SDK code. Reproduce the synthetic part after the locked install
  and wheel build in [packaging](packaging.md):

  ```sh
  CLOUDSIGMA_CONFIG=/dev/null python -I -B ci/next_candidate.py next-read-v1
  python -I -B ci/run_offline.py
  ```

## Evidence and failure handling

The trusted run name binds PR number, captured head and event `updated_at`.
Only the newest qualifying run number for that PR in the bounded 100-run
window may publish. The status URL identifies the run **and attempt**.
Report pending first, re-fetch the open PR on `master` and compare base and
head before probing and before final publication. Require that attempt's own
pending status, verify GitHub's receipt and re-read the latest status. A
provider error produces failure; cancellation, supersession, inability to
publish, missing secrets or missing evidence must never count as a pass.
A newer attempt must run **all** jobs, not just failed jobs. Re-run the
candidate after a successful trusted rerun if necessary. If the base advanced,
update the branch first. For a missing trigger (including SHA-like branch
names), use a normal branch name and a new reviewed push or reopen; never
substitute a label, dispatch on PR code or a manually posted green status.

A commit status is shared by every PR using that SHA and does not expire.
GitHub cannot atomically compare the PR and post a status. Failure before
pending can leave an older green, and failure after POST can leave a green
from an unsuccessful run. **At merge time**, independently require the newest
matching trusted run and attempt to be completed/success, not skipped, with
all three jobs successful, the same open PR/base/head, and the matching latest
status no older than 30 minutes. Recheck the exact candidate run, event and
steps. Block on ambiguity, cancellation, stale results, an overflowed queue,
conflicts or missing approvals. Requalify rather than waiving a timeout. Useful
read-only commands (set `PR` to the reviewed numeric PR):

```sh
R=cloudsigma/pycloudsigma
H=$(gh api "repos/$R/pulls/$PR" --jq '.head.sha')
gh api "repos/$R/commits/$H/statuses?per_page=100" --jq '[.[]|select(.context=="next/live-read")][0] | {state,created_at,description,target_url,creator:.creator.login}'
gh api "repos/$R/actions/workflows/next-live.yml/runs?event=pull_request_target&per_page=100" --jq '.workflow_runs[]|[.display_title,.run_number,.id,.run_attempt,.status,.conclusion]'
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
   cannot run a newly proposed target workflow. Only the first-party
   `sdk24/prgate` on that base emits `NEXT bootstrap (synthetic only)` instead
   of the paired check. Do not require a nonexistent context or interpret
   bootstrap as empirical success. Independently review the exact head and
   privileged code. An authorized operator must lock the QA slot and run an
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
   the actual target ref, stage the same secret names there, bind **only**
   `probe` and the two post-merge QA jobs in a reviewed change, verify access
   and deny PR refs, then remove repository copies and rotate. Prefer a
   dedicated least-privilege read account when available. No bot secret copies.
   This patch does not configure environments, secrets, protections or Apps.
3. **Real canary:** after bootstrap, open a useful second PR removing the
   now-unreachable bootstrap special case and its inventory assertion. First
   prove a deliberate synthetic query mismatch blocks the candidate despite
   a good provider, then fix it on a new head. Verify pending → success and
   attempt links, provider-error blocking in an isolated rehearsal, stale-head
   and re-run rejection, cancellation, title-only edit, retarget, draft,
   [fork approval](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/approve-runs-from-forks)
   and [Dependabot](https://docs.github.com/en/code-security/reference/supply-chain-security/troubleshoot-dependabot/dependabot-on-actions)
   behavior. Never execute PR code in the trusted job, even after approval.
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
