# Modern virtual-router lifecycle

Use `cloudsigma.virtual_router.VirtualRouter` for `/virtual_routers/`. The
examples below use a configured `routers` client and an existing logical
`router_uuid`. They read and prepare data only. They do not provision,
start, stop, bind, reconcile, delete or save anything.

## Check the owning account and the target router

```python
catalogue = routers.packages()
profile = routers.resource_profile(router_uuid)
capabilities = routers.service_capabilities(router_uuid)
ha = routers.ha_status(router_uuid)
```

An active subscription may have no `available_quantity`. A profile is not
a resize endpoint. Check effective capabilities rather than guessing from
`type`. A 503 `SERVICE_CAPABILITIES_UNAVAILABLE` with `apply_pending` is a
reason to wait for the pending change and read again, not evidence that a
feature disappeared. HA can return `enabled: false`; for a pair, check
`configuration_converged`, `native_health_fresh`, `private_service_ready`
and `public_service_ready` separately.

The four reads above and the four actions below preserve JSON envelopes,
including any top-level IDs alongside `objects`. The actions use `post_raw`
(fractional JSON numbers decode to `Decimal`). Pass `otp=` if required.
Empty 202 and 204 responses return `None`; inspect `routers.c.resp.status_code`
immediately on that client if the distinction matters. A 202 acknowledges
acceptance, **not** completion. The SDK's optional GET retries do not retry
these writes. See [transport](transport.md) for authentication and timeout
behavior. Keep returned request, job and operation IDs for follow-up.

| Method | Wire contract and precautions |
| --- | --- |
| `start(router_uuid)` / `stop(router_uuid)` | POST `action/?do=start` or `action/?do=stop` with `{}`. Stop interrupts traffic. Read until stopped before restarting or deleting. |
| `bind_subscription(router_uuid, subscription_id, expected_workflow_revision=revision)` | POST `action/?do=bind_subscription` with only these two integer fields. Use an eligible slot and the current **workflow** revision, not the desired configuration version. On conflict, inspect the error and reread eligibility and revision. After acceptance, reread the router and capabilities. |
| `reconcile_ha(router_uuid, request_uuid=fresh_id, operation_uuid=blocked_id)` | POST `ha/` with `action: reconcile` and both UUID strings. Only for a supported blocked native operation. Use a new request UUID and the exact operation UUID from HA status, not a member UUID. Recheck status; if still blocked, give Support the operation ID and error code. |

Do not submit another operation because a response was lost. After a timeout,
inspect router status, versions, jobs and HA operation history as applicable.
The inherited `delete` can return 202 or 204: confirm absence by reading the
router until absent/404. IP and VLAN subscriptions are not cancelled by deletion.

## Guard a full save

```python
current = routers.get(router_uuid)  # full, unprojected singleton GET
body = routers.prepare_update(current)
body['configuration']['name'] = 'office-router'  # local edit only
# After review and authorization only: routers.update(router_uuid, body)
```

`prepare_update` builds an independent copy of `type`, `configuration` and
`desired_configuration_version` (a nonnegative integer, including zero).
It leaves out top-level owner, state, status, jobs, applied versions, errors
and other managed fields. It does not validate completeness or repair a
partial GET. Never build this body from a list summary or filtered fields.
The existing `update` **does not add the guard for you**. Use the same router
ID, keep the original version and review the complete body before PUT.

* Keep every unchanged nested setting, existing child UUID and order. Omit
  UUIDs for new children; use contiguous `order` values starting at one.
  Keep required inactive flags, arrays and empty strings. Do not mix scoped
  action payloads with aggregate rows (for example [IPsec](virtual-router-vpn.md)).
* Omission preserves independently managed `openvpn_users`, `vpn.tunnels`
  and `nat.address_forwarding`; `[]` requests removal. The helper does not
  fill missing lists. This is **not PATCH** for the rest of the definition.
* With identity preserved, omit unchanged secrets. The helper removes keys
  named `password`, `pre_shared_key`, `preshared_key` and `private_key` from
  the copy. Review service-specific fields and set new secrets only when
  intentionally changing them. Never submit redaction markers or blank
  replacements, and do not log definitions or raw error bodies.
* A `cloudsigma.errors.ClientError` exposes `status_code`, `request_id` and
  `message`. For 409 `STALE_CONFIG_VERSION`, GET a fresh full definition,
  compare changes and manually reapply intent; never just change the guard
  or replay the old body. For 400 `INVALID_CONFIG_VERSION`, correct the
  guard. This is a server-side precondition, not a lock or guaranteed merge.

After an authorized save, repeat a **bounded** read with backoff and an
application deadline. Check that the intended change is present and monitor
`jobs`, `config_error_code` and `config_error`; stop on failure or timeout.
A single read can still reflect earlier state. For example:

```python
observed = routers.get(router_uuid)
desired = observed.get('desired_configuration_version')
applied = observed.get('applied_configuration_version')
synced = (observed.get('config_status') == 'in_sync'
          and type(desired) is int and type(applied) is int
          and desired == applied and desired >= 1)
registered = observed.get('registration_status') == 'registered'
lifecycle = (observed.get('state'), observed.get('status'))
```

Require synchronization, registration **and** a started router. Check the
actual service and traffic separately: sync does not establish a VPN session,
WAN readiness or packet delivery. Do not infer the old configuration stopped
forwarding just because a new apply failed.

## Empirical readiness observation (not a guaranteed contract)

In a bounded modern-router observation, explicit create requests used package
values `basic_s`, `basic_m` or `basic_l` as `type`, with a positive integer
`subscription_id`. The owner GET represented the returned router as
`type="basic"` and exposed the selected size separately as `package`.
Validate both exact values and the exact subscription before interpreting
readiness. A create 201 or action 202 acknowledges a request; neither proves
completion.

Observed `started` / `running` did not mean configuration had applied: an
unregistered, `pending` router at desired/applied version 0/0 with
`ROUTER_NOT_READY` and no jobs was still pending. A service-capabilities 503
with `apply_pending` likewise did not establish that a feature was disabled.
These are observations, not universal API guarantees; classify an unknown,
malformed or changed response conservatively and inspect it rather than
assuming a feature or state.

A pure CI observation helper can label a validated owner GET `applied` only
when the router is exactly the requested basic package and subscription,
`started` / `running`, registered, `in_sync`, idle (`jobs == []`), with no
reported config error and equal positive integer desired/applied versions
(booleans are not integers for this check). Any such label means only “ready
to attempt a separate traffic test.” It is not evidence of packet delivery,
reachability, or service correctness. The helper makes no requests, polls
nothing, and authorizes no workflow.

Public references: [lifecycle and editing](https://docs.cloudsigma.com/en/latest/virtualrouters.html#editing),
[packages](https://docs.cloudsigma.com/en/latest/virtualrouters_packages.html),
[HA](https://docs.cloudsigma.com/en/latest/virtualrouters_ha.html),
[OpenVPN](https://docs.cloudsigma.com/en/latest/virtualrouters_openvpn.html),
[WireGuard](https://docs.cloudsigma.com/en/latest/virtualrouters_wireguard.html).
