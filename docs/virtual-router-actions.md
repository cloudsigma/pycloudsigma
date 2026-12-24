# Scoped virtual router actions

Use `cloudsigma.virtual_router.VirtualRouter` with the owning account, not the
legacy `VirtualRouters`. In the examples `vr` is an authenticated instance and
`rid` is the router UUID. Every method below accepts keyword `otp` and returns
the decoded response **without** unwrapping `objects` (`None` for empty
202/204). Acceptance is not completion. Check configuration sync and the
applied revision, then verify the affected services. The SDK does not replay
writes. On conflict, read fresh state and review the change before submitting
again. On timeout, first check whether the change took effect.

## [Configuration backups](https://docs.cloudsigma.com/en/latest/virtualrouters_backups.html)

```python
from uuid import uuid4

version = vr.get(rid)['desired_configuration_version']
request_id = str(uuid4())  # fresh for this new request; retain for reconciliation
result = vr.create_backup(rid, 'before-routing-change', request_id=request_id,
                          desired_configuration_version=version)
backups = vr.list_backups(rid)
```

Select a `backup_uuid` from the current listing. `vr.restore_backup(rid,
backup_uuid, desired_configuration_version=current_version)` submits a new
desired configuration; retain the returned safety backup ID. `vr.delete_backup(rid,
backup_uuid)` deletes one backup; confirm by listing again. These are not disk snapshots.

## [Policy objects](https://docs.cloudsigma.com/en/latest/virtualrouters_policy_objects.html)

Read `vr.policy_objects(rid)` first. For each edit, use the router's **current**
`desired_configuration_version`, not the workflow revision or applied version.

```python
host = {'name': 'app-host', 'kind': 'host', 'value': '192.168.10.20'}
result = vr.edit_policy_objects(rid, 'create', object=host,
    desired_configuration_version=vr.get(rid)['desired_configuration_version'])
```

| Operation | Additional keyword arguments | Effect |
| --- | --- | --- |
| `create` | `object` without UUID | Server assigns identity |
| `replace` | `object_uuid`, `object` | Keeps identity; affects referencing rules |
| `clone` | `object_uuid`, `name` | New identity |
| `import` | `catalogue` | Provider remaps identities and group references |
| `delete` | `object_uuids` (list) | Remove references first |
| `bindings` | `bindings` | Supply the desired collection, not a patch |

Do not mix operations. The SDK forwards nested catalogue and binding content
as supplied; it does not invent a schema or merge with existing state.

## Named mappings and managed users

* [Address forwarding](https://docs.cloudsigma.com/en/latest/virtualrouters_address_forwarding.html):
  `vr.add_nat_address_forward(rid, 'web-host', external_address='203.0.113.11',
  target_address='192.168.10.10')` enables forwarding and adds or updates by
  name. Use an attached public address and a usable LAN host, not the aggregate
  configuration field names. `vr.remove_nat_address_forward(rid, 'web-host')`
  removes that mapping.
* [OpenVPN](https://docs.cloudsigma.com/en/latest/virtualrouters_openvpn.html):
  `vr.add_openvpn_user(rid, 'alice', password=secret)` creates a user or rotates
  the existing user's password. Obtain the 12–256 character secret privately.
  `vr.remove_openvpn_user(rid, 'alice')` needs no password. Never log raw
  requests, responses, tracebacks with locals, or the client's last response.
  The add method suppresses provider error text that could echo the secret;
  SDK errors retain their type, HTTP status and safe request ID. For 401 read
  `AuthError.response_request_id` (not `request_id`); missing, nonprintable or
  password-containing IDs become `None`. The error omits the response body.

## Read-only diagnostics

* [`vr.routing_status(rid)`](https://docs.cloudsigma.com/en/latest/virtualrouters_routes.html) — running routing state.
* [`vr.application_catalogue(rid)`](https://docs.cloudsigma.com/en/latest/virtualrouters_application_control.html) — application control catalogue.
* [`vr.domain_filtering_report(rid)`](https://docs.cloudsigma.com/en/latest/virtualrouters_domain_filtering.html) — filtering report.
