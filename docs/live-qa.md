# Reading the next QA gate

The automatic master workflow runs two independent, required collection GETs
on the same next QA endpoint with `limit=1`:

| Smoke check | SDK binding | Path relative to `/api/2.0/` |
| --- | --- | --- |
| `virtualrouters.list` | `resource.VirtualRouters.list` (legacy) | `virtualrouters/` |
| `virtual_routers.list` | `virtual_router.VirtualRouter.list` (modern) | `virtual_routers/` |

Neither check retries against the other route. A 404 on either fails smoke,
even when the other passes. Only `vpn_tunnels.list` tolerates a client 404.
The separate tunnel probe still requires successful smoke, and owned-resource
lifecycle remains gated on the entire read-only job.

Inspect `smoke-<run_id>` for check names, statuses, HTTP error codes when
available and totals. A skipped probe has no expected artifact; a probe that
ran must supply `tunnel-probe-<run_id>`. Do not infer lifecycle coverage from
successful reads. If legacy alone returns 404, ask the next API owner to
confirm route availability, account scope or retirement before proposing any
policy change. Share only run references and sanitized statuses. Keep the
release gate closed pending resolution; do not switch routes or run mutations
as a diagnostic.
