# Release notes

## Unreleased — development checkout only

- Add [bounded readiness polling](docs/readiness.md) and typed offline examples.
  Caller-supplied reads and predicates do not replay a state-changing request.
- Extend the source package's Python range and both offline CI matrices through
  CPython 3.14. See [qualification scope](docs/packaging.md); this does not
  widen the released 3.0.0 wheel's compatibility.
- Run a separate, roster-checked offline suite after the original 507 tests,
  including [synthetic field and pagination checks](docs/field-contracts.md).
  No live API coverage is inferred from these tests.
- Add a [read-only NEXT preflight and manual admission check](docs/next-pr-gate.md).
  Neither changes required statuses, provisions credentials nor merges a PR.

## 3.0.0 — 2026-12-24

CloudSigma SDK 3.0.0 supports CPython 3.10–3.12 and CloudSigma API 2.0.
Follow the [installation and checksum instructions](README.md#install) for
the GitHub wheel. Use PyPI only if it lists this exact version.

### Breaking changes for 2.x applications

- **Retired router bindings:** the legacy `/virtualrouters/` family, its
  child resources and standalone `/tunnels/` bindings are removed. Port to
  `cloudsigma.virtual_router.VirtualRouter` on `/virtual_routers/` using the
  [router migration guide](MIGRATION-3.md#replacing-legacy-routers). There is
  no automatic fallback, alias or conversion of IDs and configurations.
- **Transport:** plan for a 15-second default timeout, no environment-derived
  proxies or credentials by default, and rejection of redirects and off-origin
  requests. Review explicit credentials and endpoint settings before cutover.
- **Transfers:** resumable upload accepts only Basic or no authentication.
  Review [upload restrictions](docs/upload.md) rather than downgrading auth.

Follow the [migration checklist](MIGRATION-3.md) in a separate environment.
To roll back, stop writes, reconcile outstanding operations and restore the
previous application and pinned dependencies. This does not reverse API calls.

### New and changed behavior

- **HTTP:** finite timeouts, explicit proxy/environment policy, origin and
  redirect checks, status-only request logging, 401 details, Digest and OTP
  handling. [Bounded GET retries](docs/transport.md) are opt-in, not write retries.
- **Reads:** keep complete collection envelopes, iterate bounded pages,
  discover methods with OPTIONS and check service account logins. Handle
  [empty 202/204 responses](docs/client.md) without assuming completion.
- **Writes and prices:** send [bare create definitions](docs/resource-contracts.md)
  and preserve [quote or purchase totals and line items](docs/price-envelopes.md)
  without changing legacy unwrapping.
- **Images:** [direct raw upload, bounded download and upload CLI](README.md#transfer-drive-images),
  plus [chunk recovery](docs/upload.md) that probes uncertain sends rather
  than blindly repeating them. Resumable uploads enforce Basic or no auth;
  legacy chunk links no longer follow redirects or inherit environment credentials.
- **Modern virtual routers:** [lifecycle, HA and versioned saves](docs/virtual-router-lifecycle.md),
  [IPsec](docs/virtual-router-vpn.md), [backups, policy, NAT, OpenVPN users and diagnostics](docs/virtual-router-actions.md),
  [traffic reporting, exports and private profiles](docs/virtual-router-exports.md).
- **Verification:** [operation map and documentation drift checks](api_contract/README.md),
  [reproducible development dependency export](ci/README.md) and
  [archive and installed-wheel checks](docs/packaging.md).

### What the checks cover

The installed-wheel and development dependency suites run on CPython 3.10,
3.11 and 3.12. The two [required PR checks](docs/next-pr-gate.md) pair a
synthetic contract test of the proposed SDK with five independent read-only
requests from trusted code. [Post-merge QA](docs/live-qa.md) checks five SDK
reads and four direct API routes, then creates, reads, renames and deletes
an isolated tag and an empty 1 GiB drive and checks that both are gone.
These checks do not certify every provider, router provisioning, subscription
purchases or every field in the operation map.
