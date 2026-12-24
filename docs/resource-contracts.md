# Resource create contract helpers

`ResourceBase.create()` retains its historical behavior: a bare mapping is
wrapped as `{"objects": [mapping]}`. The four published request examples below
show bare definitions instead. Each resource now exposes
`create_definition(mapping, query_params=None, otp=None)` to send the mapping
unchanged; existing callers and defaults are unchanged. A successful response
is decoded with the established SDK behavior (including single-object
`objects` unwrapping).

| Resource | Request route | Evidence |
|---|---|---|
| `BackupScheduler` | `POST /backupschedulers/` | Scheduler recipe examples use a bare definition. |
| `Snapshot` | `POST /snapshots/` | Snapshot create example uses bare `drive`, `meta`, and `name`. |
| `VirtualRouter` | `POST /virtual_routers/` | Minimal working configuration curl example uses a bare definition. |
| `RemoteSnapshot` | `POST /remotesnapshots/` | Route is declared, but the create example reuses local `/snapshots/`; helper preserves the declared route and does not claim provider acceptance. |

All four methods require a mapping and forward it through the normal authenticated
client, with configured timeout, redirect refusal, request logging hooks, and
standard response/error decoding. They do not retry, normalize fields, or
redirect between local and remote snapshot routes. The methods are explicit
compatibility alternatives; they do not make a speculative change to legacy
`create()`.

## Subscription wire limitation

`Subscriptions.create` and `SubscriptionCalculator.get_price(amount, period,
resource_type)` retain their legacy behavior. Generic response decoding
unwraps an `objects` member from calculator responses, which can discard a
separate top-level aggregate `price`. A correct aggregate-preserving API needs
an explicit envelope-preserving POST in the generic client; this phase does
not alter `generic.py`. Therefore no multi-item aggregate helper is claimed
here. Do not infer the aggregate total from item prices. The create-body
question for subscriptions also remains unchanged because the parity evidence
identifies envelope loss, not a documented incompatible subscription body.

## Offline evidence

`tests_offline/test_resource_create_contracts.py` and the added scheduler test
use synthetic transport fixtures to assert the exact POST method, host/path,
bare JSON request body, 201 response decoding, and returned UUID. These tests
prove SDK wire construction and decoder behavior only, not provider acceptance
or live resource creation. No live API requests were made.
