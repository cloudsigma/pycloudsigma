# Bounded read-only readiness polling

`cloudsigma.readiness.wait_until` repeatedly invokes a caller-provided fetcher
and returns the first observation accepted by a predicate. It has a monotonic
deadline for starting subsequent reads and a separate hard attempt cap. The first
read is immediate. **Ready is checked first**, even if the terminal predicate
would also match. A read that returns after the deadline can still succeed or
raise `TerminalStateError`; if neither predicate matches, it times out without
another read or sleep. The helper cannot interrupt a running request. Configure
connect and read timeouts independently; the latter limits inactivity, not
wall-clock duration. Fetcher, SDK, and predicate errors propagate as-is;
404, permission failures, malformed payloads, and transport failures are not
silently treated as “not ready.” No write is performed or replayed.

The library deliberately does not guess asynchronous-operation schemas or
terminal states. Use documented resource fields and supply explicit predicates.
The SDK already has WebSocket object wait helpers; prefer them when an event
subscription fits. This helper is a small fallback for callers that need bounded
GET polling or a custom readiness condition. Resource pagination is separate:
`iter_pages` bounds page count but is not a resource-readiness wait.

```python
from cloudsigma.readiness import wait_until
from cloudsigma.resource import Drive, Server

# These instances use the normal SDK configuration and credentials. Their
# per-request timeout is distinct from wait_until(timeout=...).
server = Server(timeout=(3, 8))
server_state = wait_until(
    lambda: server.get(server_uuid),
    ready=lambda obj: obj.get("status") == "running",
    timeout=90, interval=2, max_attempts=50,
)

drive = Drive(timeout=(3, 8))
empty_drive = wait_until(
    lambda: drive.get(drive_uuid),
    ready=lambda obj: obj.get("status") == "unmounted",
    timeout=60, interval=2, max_attempts=35,
)
```

The examples are usage templates, not credentials or executable network-free
programs; the SDK instances require a configured API. Runnable offline examples
are in [the typed examples](../examples/readiness_offline.py). After installing
the checkout’s wheel, run `python -I -B examples/readiness_offline.py`.

## Start/stop and safe reconciliation

Issue a state-changing action exactly once, then poll with a GET. If an action's
response is lost or times out, do not call it again automatically: inspect the
resource with `get(uuid)` and reconcile against its desired state first. A GET
failure, including 404 or permission denial, is not proof that a write failed.
Only after an explicit operator decision should another write be attempted.

For teardown, poll the resource's documented safe precondition (for example a
server `status == "stopped"` before deletion, or a drive `status == "unmounted"`
before a destructive action). Call `delete` once, then verify removal separately
using an application-specific strategy. This generic helper does not suppress
404 or infer deletion from it. Clean up only resources created by the caller,
using their recorded identifiers, and retain ownership/cleanup notes; never
include identifiers or observations in logs or readiness exceptions.

`ReadinessTimeout.attempts` reports the number of reads and its message omits
payloads. `TerminalStateError` is raised only when the supplied terminal
predicate says so. An exception from the SDK fetcher propagates unchanged.
