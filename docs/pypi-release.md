# Final SDK release automation

## 3.1.3 publication record

Both [PyPI files](https://pypi.org/project/cloudsigma/3.1.3/#files) match the [signed GitHub release](https://github.com/cloudsigma/pycloudsigma/releases/tag/v3.1.3).
The [wheel run](https://github.com/cloudsigma/pycloudsigma/actions/runs/52097798720) uploaded the wheel but stopped on
an HTTP 404 during readback. A separate reconciliation request returned HTTP
503. [PR #133](https://github.com/cloudsigma/pycloudsigma/pull/133) merged
after its preflight deadline. The reviewer [rejected that deployment](https://github.com/cloudsigma/pycloudsigma/actions/runs/52117825196)
before any publish step ran. The [source-only run](https://github.com/cloudsigma/pycloudsigma/actions/runs/52125406220)
then published the original source archive without resubmitting the wheel.
Both signatures, historical file hashes and clean installs were verified.
See [artifact verification](packaging.md#verified-313-artifacts).

These runs are historical evidence, not a procedure to repeat. Use the
[protected NEXT preflight](next-pr-gate.md) immediately before merging;
GitHub can still show a green status after the independent cutoff. If public
indexes disagree, compare the project, version, Simple index and actual file
bytes using read-only requests. Never retry a submission to test availability.

The temporary recovery steps are not part of the ordinary publisher. Its
verifier checks the public index up to four times, with delays of 0, 5, 10
and 15 seconds. A read failure can therefore leave a partial release even
when the upload succeeded. Follow the incident procedure below; the read
window is not permission to repeat an upload.

## Normal publication path

This workflow is deliberately dormant until a distinct reviewed protected-master change introduces `releases/pypi/final.json`. No such manifest is included here. This implementation does not promote v3.0.0, any 2.x release, pre-release, alias, RC, tag event, draft, rerun, fork, PR, or manually requested publication. `workflow_dispatch` is verification-only (`verify_only=true`); it never enters the publish job. A future manifest-only push is the sole publication trigger.

## Evidence schema (schema 2)

The manifest is committed only after the SDK release has completed and independently qualified. Example values below are synthetic test data, not valid production release evidence:

```json
{
  "schema": 2,
  "promoter": {"login": "synthetic-promoter", "id": 900001},
  "project": "cloudsigma",
  "version": "3.4.2",
  "tag": "v3.4.2",
  "release_id": 773311,
  "repository": "cloudsigma/pycloudsigma",
  "repository_id": 10505964,
  "owner_id": 2410618,
  "commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "assets": {
    "cloudsigma-3.4.2-py3-none-any.whl": {"id": 99101, "size": 12000, "sha256": "<64 lowercase hex>"},
    "cloudsigma-3.4.2.tar.gz": {"id": 99102, "size": 9000, "sha256": "<64 lowercase hex>"}
  },
  "qualification": {
    "offline": {"run_id": 78001, "workflow": ".github/workflows/offline.yml", "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
    "package": {"run_id": 78002, "workflow": ".github/workflows/dev-closure.yml", "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
    "live_qa": {"run_id": 78003, "workflow": ".github/workflows/live-qa.yml", "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
  }
}
```

Real future release must supply exact API IDs, full signed source commit, immutable asset IDs and byte pins, exact successful first-attempt qualification run IDs, and the same nominated human promoter login/ID in schema 2 and repository variables `PYPI_PROMOTER_LOGIN` and `PYPI_PROMOTER_ID`. Both values must be deliberately configured by the repository owner to a distinct human already authorized to merge; this change does not nominate anyone or configure either variable. The login must be well-formed and match exactly across the manifest, repository variable, run identities, and merge record; the ID must be a positive canonical decimal integer. Push actor and triggering actor, the official run actor/triggering actor (`User`), exact manifest PR merger, and both configured/manifest identities must agree. The associated manifest PR author remains `rjcloudsigma`; source release author/uploader and qualification authorities remain `rjcloudsigma`. Exact PR details are fetched by associated PR number to verify `merged_by`. Rob may still run `workflow_dispatch` with `verify_only=true` without any promoter designation; it remains verification-only and cannot publish. Helper verifies the repo/owner IDs, official run/actor/trigger, exact protected master workflow SHA, manifest-only commit, annotated signed tag and signed source commit, published non-draft/non-prerelease release, exact release asset inventory and API digests, downloaded bytes, qualification runs, and PyPI project/version vacancy. Only wheel and sdist are permitted; no rebuild occurs in the release job. Asset lookup is by exact official API ID, no user-provided URLs.

## Job boundary and actions

Top-level permissions are empty. Unprivileged verification has only `contents: read` and runs before deployment. Approval-gated `pypi` is the only job with `id-token: write`; it has no checkout, dependency install, build, arbitrary input URL, or manual token exchange. It bootstraps reviewed helper bytes from raw.githubusercontent.com at the exact triggering full SHA, without redirect following, and checks a fixed SHA256. It independently repeats source/evidence/PyPI checks after approval. It stages exact bytes into isolated single-file directories, publishes wheel first, then requires exact wheel-only PyPI readback before sdist. Pinned PyPA action `pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086`, attestations on, verbose off, no credentials, and no skip-existing.

The unprivileged verifier and the post-approval publisher both recheck the same distinct-human promoter gate; the post-approval path also retains the sole-immediate-parent manifest check. No alternate identity is accepted for source, release assets, qualification, or PR authorship. A final `always()` reconciliation runs after the last publish step. It is read-only; it must not retry or repair. Operators must independently reconcile both package files, hashes, metadata and provenance after every outcome. A wheel-only intermediate is a hold, never permission to resume automatically. A conflict, missing evidence, uncertain response, cancellation, or mismatch requires an incident and no retry/repair.

The pinned PyPA action still has the previously reviewed supplier limitations: action source is pinned but its container reference is SHA-named rather than an enforced image digest; its OIDC Requests flow can follow redirects; Twine can retry bounded same-byte POSTs after 5xx. This workflow does not manually exchange tokens or implement a submission retry. These limitations are not represented as solved; owner must establish and review suitable upstream/runtime trust controls and validate PyPI project trust before activation. Do not interpret HTTP 200 idempotent behavior as proof of insertion or provenance.

## Prior activation gates (not granted here)

Before activation, the owner must verify exact existing Trusted Publisher settings at `https://pypi.org/manage/project/cloudsigma/settings/publishing/`: owner `cloudsigma`, repository `pycloudsigma`, workflow `pypi-release.yml`, environment `pypi`; no broader matching publisher. Separately protect master, require review of manifest-only final release changes, create the empty `pypi` environment with master-only branch policy and no admin bypass, and set an independent environment reviewer/no self-review. Confirm no authorized bypass or changed trust. Activation requires a later code review and actual future final evidence; this delivery performs none of those actions.

## Rehearsal and limits

`workflow_dispatch` is verification-only and is intentionally incapable of publishing. Offline tests use only synthetic future release IDs and mocked official responses with sockets denied. They do not prove live API schema behavior, PyPI acceptance, workflow execution, OIDC trust or publisher correctness. Helper is standard-library-only and does not import SDK code.

## Final-only operating sequence

1. Complete all SDK changes and the protected rollout, including real cleanup
   acceptance. Keep `cloudsigma` 2.0.0 available to legacy users. The original
   GitHub v3.0.0 release is not a candidate for this workflow. It accepts
   canonical stable `3.MINOR.PATCH` versions with a positive minor number.
2. Before adding any manifest, verify the [PyPI project dashboard](https://pypi.org/manage/projects/),
   project permissions, exact publisher row above, and the protected `pypi`
   environment. Require **only** branch `master`, no administrator bypass,
   a designated independent reviewer and no self-review. Recheck these settings
   out of band. The workflow cannot grant or establish these permissions.
3. Rehearse the installed workflow on protected master via **Run workflow** with
   `verify_only` checked. Without a manifest this runs only the offline controls:
   no release qualification, approval or token. Manual dispatch cannot publish.
4. Freeze unrelated merges. On the final signed SDK `master` commit, capture the
   successful first `push` run of `live-qa.yml` and independently verify its
   cleanup receipts. Run `offline.yml` and `dev-closure.yml` by manual dispatch
   on that same master revision. Require complete passing 3.10–3.14 jobs and the
   development export check. The manifest's historical `package` key refers to
   `dev-closure.yml`; the actual wheel package tests run in `offline.yml`.
   Check the new signed annotated tag and target, protect that release tag,
   and publish the stable GitHub release at the exact full source SHA with
   **only** the reviewed wheel and source archive as attached assets. Keep
   checksums in the notes and approved evidence, not a third attachment.
5. A separate protected PR authored by Rob adds or replaces only
   `releases/pypi/final.json`; the distinct nominated human promoter merges it.
   Verify every ID, digest, size, release asset,
   workflow and capture on that PR. Only merge after independent review and
   confirmation of the controls above. Squash so the source commit is the sole
   parent of the signed manifest commit. Do not mix a manifest with code or
   workflow changes. The master push automatically starts verification. A
   stale base, unprotected ref, wrong actor, unsuccessful or skipped required
   job, duplicate identity or non-vacant target stops the release.
6. Review the exact manifest and verification evidence before approving the
   `pypi` deployment. The verifier independently checks the release assets
   and public index again. It never executes the wheel or archive. The wheel
   must be the only observed target file before the staged source archive is
   rehashed and released. Readback waits are bounded GETs only. A separate
   job without write or OIDC permissions checks the completed pair.
7. On runner loss, cancellation or any failure, inspect PyPI independently.
   Never rerun a submission to find out if it succeeded. No files, one file,
   or any mismatch requires owner reconciliation; preserve evidence and do
   not delete, repair, or overwrite. Even if both hashes match, confirm the
   project history, publisher identity and attestations before calling the
   release complete. Use a fresh supported Python virtual environment to
   install the exact final version from PyPI and check the version and
   dependencies (`python -m pip check`). Record the run URLs and outcome.
