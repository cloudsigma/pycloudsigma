# Release notes

## Unreleased — v3

**Upgrading from 2.x?** Read the [migration checklist](MIGRATION-3.md) before
switching. This candidate targets CPython 3.10–3.12 and CloudSigma API 2.0.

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

**Breaking change:** v3 removes the legacy `/virtualrouters/` resources,
router-specific children and standalone `/tunnels/` API. [Migrate explicitly](MIGRATION-3.md#replacing-legacy-routers)
to `cloudsigma.virtual_router.VirtualRouter` on `/virtual_routers/`; no
fallback or compatibility alias is provided. Live QA requires the modern list.
Offline coverage does not certify provisioning, purchases or provider availability.
