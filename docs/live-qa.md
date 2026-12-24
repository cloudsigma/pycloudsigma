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
