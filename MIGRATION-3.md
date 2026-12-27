# Migrating from cloudsigma 2.x to v3

**3.1.3** is a fresh packaging release of the 3.1.2 SDK source, with the same
SDK functionality and dependencies. The 3.1.0 release
changed the SDK, not the API version. Keep your
location's `/api/2.0/` base URL. Test in a fresh [virtual environment](README.md#install)
with CPython 3.10–3.14 for 3.1.3. Python 2 and earlier Python 3 versions are
no longer supported. The prior v3.0.0 artifact remains limited to Python
3.10–3.12. Install [3.1.3 from PyPI](https://pypi.org/project/cloudsigma/3.1.3/#files) in the new
environment with `python -m pip install 'cloudsigma==3.1.3'`, then run
`python -m pip check`.

Keep the 2.x application, virtual environment, configuration and dependency
pins intact. Compare bounded reads first. Before switching writers, stop the
old workers and reconcile in-flight operations by ID. If you need to roll
back, stop the new workers, check outstanding operations again and restore
the previous application and environment together. A package downgrade does
not undo provider changes or restore retired services.

### 3.1.0 runtime changes (also present in 3.1.3)

For CPython 3.13 or 3.14, use a verified 3.1.3 artifact; do not override the
v3.0.0 wheel’s Python restriction. Test the upgrade separately using the
[packaging qualification steps](docs/packaging.md). To replace an unbounded status loop, supply a GET
and an explicit desired-state predicate. Set request timeouts independently
and reconcile ambiguous writes instead of repeating them. Review the
[synthetic field examples](docs/field-contracts.md) against your own response
shapes and permissions; they are not a live compatibility guarantee.

## Review these defaults first

| If your 2.x application relied on… | Change to make |
| --- | --- |
| An unbounded HTTP wait | `GenericClient` now defaults to 15 seconds. Set a positive finite timeout or `(connect, read)` pair in seconds. Read timeout measures inactivity, not a wall-clock deadline or body limit. |
| Environment proxies, CA settings or `.netrc` | Requests `trust_env` defaults to `False`. Prefer explicit `proxies`; opt into `trust_env=True` only in a trusted environment. A borrowed Session's `trust_env` is changed too. Review its auth, cookies, hooks and adapters. |
| Redirects or arbitrary absolute URLs | Use the final trusted HTTPS endpoint. Redirects are not followed; 3xx raises `ApiClientError`. Cross-origin and userinfo URLs are refused. Construct a new client for another origin. |
| Configuration overriding arguments | Explicit endpoint, credentials and login method take precedence. Omitted values use configuration; empty strings are not a fallback. Supply both username and password for Basic (default), Digest or session; `none` needs an endpoint but no credentials. |
| Logging whole requests or parsing error text | Built-in HTTP logging reports status only. Redact service messages, raw responses, transport exceptions and custom hooks. Do not dump `client.resp`. |

For decoder-produced 401 `AuthError`, use `response_body` (decoded text,
not necessarily JSON) and `response_request_id` (`X-REQUEST-ID` or `None`).
Legacy `message` still holds the ID, `request_id` is `''`, and `args` remains
`(message, 401, '')`. Do not parse `message` as the error body.

## Authentication and retries

`login_method="digest"` negotiates a fresh Requests challenge per operation;
it can resend the body once. Use TLS even with Digest. Explicit `otp=` is
incompatible with Digest. Where accepted, supply a six-digit string for
one request only. A configured Base32 `secret` can generate a session-login
code, not an OTP for every operation. Never log either value. Do not replay
a code or downgrade authentication after a challenge.

With a configured account, opt in to [GET retries](docs/transport.md) like this:

```python
from cloudsigma.resource import Server

servers = Server(timeout=(5, 15), retry_attempts=3, retry_time_budget=30)
page = servers.list_raw(query_params={"limit": 10})
```

- Default: one attempt. The example allows **three total attempts per GET**,
  including `get_raw`, for 429/502/503/504 or `ConnectTimeout`. No retry for
  read timeouts, explicit OTPs, login, OPTIONS or writes.
- Full jitter starts at 0–0.25 seconds and doubles to a 2-second cap.
  `Retry-After` seconds or HTTP date replaces jitter; a wait above 10 seconds
  or at least the remaining budget stops retrying rather than retrying early.
- The default 30-second retry budget limits scheduling and individual socket
  timeouts when enabled, not elapsed time across pages or an in-flight call.
  Upload protocols have [separate recovery rules](docs/upload.md).

## Update response handling before enabling writes

1. **Collections:** `list()` and `list_detail()` keep object-list results.
   `list_raw()` and `list_detail_raw()` preserve one decoded envelope including
   `meta`, `objects` and unknown fields. Generic GET fractions normally become
   floats, not original JSON text. Custom clients need `get_raw()`; it bypasses
   `_process_response` overrides. Use [bounded iterators](docs/client.md) on
   supported collections. Inheritance alone does not prove route support.
2. **Discovery and service accounts:** `options()` reports advertised methods,
   not authorization. `Accounts.check_login_with_return_uuid()` requires
   service authentication; do not assume a UUID field or a new session.
3. **Acknowledgments:** ordinary empty 202/204 responses return `None`; check
   `resource.c.resp.status_code` before another call. Handle malformed JSON
   and ordinary empty 200/201 as decode errors. A 202 is not completion.
   Retain IDs, check state with bounded reads and investigate uncertain writes
   before any resubmission. Disable application-level blind write retries.
4. **Creates and pricing:** existing `create()` wrapping and `get_price()`
   are not replaced. Opt into [bare definitions](docs/resource-contracts.md)
   or [price envelopes](docs/price-envelopes.md) explicitly. `post_raw()`
   preserves fractional numbers as `Decimal`. A calculator quote is not a
   purchase; never use `Subscriptions.create_raw()` to test a price.
5. **Routers:** migrate legacy `/virtualrouters/` integrations deliberately,
   not by renaming the class or replacing a URL. See [replacing legacy routers](#replacing-legacy-routers).
   For full PUT, call `prepare_update()` on a fresh complete GET, preserve
   `desired_configuration_version` and review the body. `update()` does not
   add a guard. On conflict re-read and reapply intent, not just the version.
6. **Transfers:** choose [direct, resumable or legacy CLI](README.md#transfer-drive-images)
   explicitly. Resumable `Upload` supports Basic or no auth only. Session/OTP,
   Digest, custom clients, borrowed sessions and `trust_env=True` now fail at
   construction; do not switch to weaker auth automatically. Pre-cancellation
   or an expired deadline can raise `UploadError` during construction.
   Legacy `Drive.upload_chunk()` sends once without auth or ambient settings;
   check the raw response for 2xx, not just absence of an exception. Verify
   the target before resuming. Check for partial local output and billable
   drives even when the command failed.

Run the [installed-wheel tests](docs/packaging.md) first. For any authorized
provider validation use a separate test account, inventory resources before
and after, and [clean up by verified ID](README.md#before-making-changes).

## Replacing legacy routers

V3 removes `cloudsigma.resource.VirtualRouters`, `cloudsigma.router_reads`
(`VirtualRouterReads` and `VirtualRouterPolicyRead`) and these `resource`
classes: `Lans`, `IpAliases`, `Upstream`, `PortForwards`, `AddressForwards`,
`VrFwPolicies`, `VrFwFilters`, `Routes` and `VpnTunnels`. Old imports fail;
there is no URL substitution, retry on 404 or automatic conversion of IDs,
payloads or existing routers. This is an SDK decision, not a claim that every
provider has withdrawn those endpoints. Independent `FirewallPolicy` and
`BackupSchedulerReads` remain available.

With your existing explicit connection settings in `options`:

```python
from cloudsigma.virtual_router import VirtualRouter

routers = VirtualRouter(**options)
page = routers.list_raw({'limit': 1})  # one /virtual_routers/ envelope with objects and meta
```

- Use `list()` for the object list (including empty or single-item results),
  `list_detail_raw()` for a complete detail page and `get(router_uuid)` for
  one modern router. Raw collection reads use the generic numeric decoder,
  not the removed readers' `Decimal` policy. Do not log full configurations.
- Review modern package and service capabilities. Use `create_definition()`
  for a bare definition. LAN, DHCP, routing, firewall and forwarding settings
  live in the desired configuration; use a fresh versioned full save or a
  documented scoped action, not the old child CRUD bodies or feature toggles.
  There is no general replacement for legacy key export or log actions.
- For IPsec, use `list_tunnels(router_uuid)` to read `configuration.vpn.tunnels`
  and `add_ipsec_tunnel`, `edit_ipsec_tunnel` or `remove_ipsec_tunnel` with
  the router UUID and a modern action payload. These are not standalone tunnel
  CRUD. Check [IPsec status](docs/virtual-router-vpn.md) after acceptance.

See the [modern guides](README.md#virtual-routers) for versioned updates and
scoped actions. Validate migration against an authorized test account first.

## Finding specialized readers

The [method index](api_contract/operations.csv) uses paths relative to
`cloudsigma`. For example, `resource.Server` means `from cloudsigma.resource
import Server`. Check the route and filters there before replacing older calls.

- [Pricing and ledger](src/cloudsigma/account_reads.py), [snapshot](src/cloudsigma/snapshot_reads.py),
  [backup scheduler](src/cloudsigma/scheduler_reads.py) and [VMware](src/cloudsigma/vmware_read.py)
  readers preserve complete HTTP 200 mappings and use `Decimal` for fractions.
  They are not drop-in aliases for the generic object-list methods.
- The [SSH public key reader](src/cloudsigma/public_key_read.py) uses the
  generic decoder. Verify returned key material before trusting it.
- A reader name does not restrict the underlying client's permissions.
  Some classes inherit mutations or expose bulk deletion. Use least-privilege
  credentials and never log unfiltered envelopes.
