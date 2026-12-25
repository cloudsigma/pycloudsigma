# Manual NEXT router read comparison

**Disabled by default.** No workflow, PR, schedule or discovery mode. An empty
collection is not a router fixture. Synthetic tests do not count as NEXT reads.

## Before running

1. Obtain a new authorization for this run from the NEXT QA custodian. In the
   private fixture inventory verify the exact account UUID, router UUID, ownership
   (not shared/delegated access), isolation from customers and other networks,
   synthetic-only configuration, no secrets, no real traffic and no billing.
   Reserve exclusive use for the observation window; coordinate with other QA
   users. Do not infer any of this from the API list. Without this independent
   record and a dedicated QA login, **stop**. Never provision a fixture here.
   The [router guide](https://docs.cloudsigma.com/en/latest/virtualrouters.html)
   describes prerequisites including entitlement, a subscription, public IPv4
   and a subscribed VLAN. Do not buy or allocate them or start a router.
2. Use a trusted Linux terminal and reviewed clean checkout with its wheel
   installed in a fresh venv using the matching `ci/requirements-X.Y.lock`
   and the build/install steps in `.github/workflows/offline.yml`. No shell
   tracing, debug instrumentation, session recording or credential-bearing logs.
   Inject `CLOUDSIGMA_QA_USERNAME` and `CLOUDSIGMA_QA_PASSWORD` from a private
   secret manager into the process only. No account config or alternate origin.
3. Have the operator prepare a private regular file outside the checkout, owned
   by the caller, mode 0600, at most 1024 bytes. The approval string attests to
   step 1 for these specific identifiers; it is not a signed provider assertion.
   Replace placeholders privately with canonical lowercase nonzero UUIDs from
   that inventory and an integer Unix expiry more than 180 and at most 900
   seconds ahead. Do not put identifiers or credentials on the command line.

   ```text
   {"approval":"NEXT:owned-isolated-synthetic-no-cost:ten-reads",
    "account":"<QA account UUID>","router":"<approved router UUID>",
    "expires":<Unix seconds>}
   ```

4. With that process environment and a terminal on stderr, run once:

   ```sh
   .venv/bin/python -I -B ci/run_router_fixture.py < /private/path/approval.json
   ```

   Retire the private approval file after use per local policy. Keep only
   sanitized outcomes, UTC window, reviewed commit and wheel digest. Never
   publish the account, router, headers, response bodies or error messages.

## Evidence and limits

The helper pairs a direct HTTPS GET with an installed SDK call at
`https://next.cloudsigma.com/api/2.0/`. First it verifies
[`profile/` UUID](https://docs.cloudsigma.com/en/latest/profile.html), then
`virtual_routers/?limit=1` with [pagination](https://docs.cloudsigma.com/en/latest/pagination.html)
limit 1, offset 0, total count 1, no continuation and exactly the approved
UUID. If present, `owner.uuid` must match too. The current guide describes
**accessible** routers, not guaranteed owner or isolation fields. The separate
custodian proof is mandatory even if owner is returned. No selection from
results, follow-up links, detail or singleton reads.

The only suffixes under `virtual_routers/{approved UUID}/` are
`application-catalogue/`, `backups/`, `ha/`, `ipsec/capabilities/`,
`ipsec/status/`, `policy-objects/`, `resource-profile/`, `routing/status/`,
`service-capabilities/` and `traffic-reporting/` (retention settings only).
See [operation bindings and guide links](../api_contract/operations.csv).
No VPN profiles or keys, reports, events, traffic records, logs, mutations,
subscription requests or cleanup operations.

At most 24 GETs, 650 ms between requests, 4 s connect / 10 s read inactivity,
180 s process alarm, 512 KiB per identity-encoded JSON response. No proxies,
redirects or retries. Each pair requires two HTTP 200s, equal decoded JSON
including value types and array order, and equality with the SDK result after
its normal IPsec `objects` unwrapping. Empty collections can match, not empty
bodies. Invalid UTF-8, duplicate keys and nonfinite numbers (including float
overflow) stop at the offending response. Matching HTTP 200s still fail the
pair for error markers or negative/ambiguous `supported` or `success` flags,
including in nested records and IPsec singleton or multi-row `objects`.
Bare collections and `objects` require nonempty record rows when populated.
Even `error_type` or `error_point` alone is a failure, including before
IPsec normalization. Check markers and failure statuses regardless of case
and surrounding whitespace. A named service, feature or capability may
advertise `supported: false` as data; this never excuses errors or an
unsupported result row. The exclusive list requires the reviewed pagination
keys and a single row. Traffic settings require a nonnegative integer
revision and, if supplied, boolean `enabled`, integer `retention_days`
(1–30) and integer `max_events` (1000–100000); no event envelope.
This tests transport and decoding, **not** full endpoint schemas or
feature availability. Even legitimate volatile changes can fail comparison.

Only exit 0 plus the final ten-pair receipt is a complete observation. On a
failure the two statuses are direct then SDK (`None` means no response seen).
A refusal, unsupported route, ambiguity, malformed response, quota signal,
timeout or mismatch stops the run. Later routes are untested. Do not count
failed or skipped pairs, infer SDK error mapping, retry automatically or relax
checks to obtain a pass. Ask the custodian to investigate privately.
