# Prepaid router lifecycle: offline qualification only

This is a protocol fixture, **not** permission or a tool to provision anything.
It is independent of the earlier [no-cost ten-read check](router-fixture.md).
There is no workflow, scheduler, account access, live switch, credential prompt,
billing call or real network adapter. **Live coverage: zero types.**

This document describes offline simulations only. The router lifecycle runner is
CI-only with sockets denied; it never provisions or controls a real router.
Real router lifecycle execution is not implemented or permitted in CI.

With an installed wheel and the reviewed `ci/subscription_plan.py` and
`ci/subscription_once.py` from the subscription QA change integrated:

```sh
python -IB ci/run_router_lifecycle.py
```

No arguments. The runner imports the existing socket-denial hook before the
SDK and checks discovery and successes against `ci/router-lifecycle-tests.txt`.
The separate `router_lifecycle_cases.py` deliberately does not expand ordinary
extended discovery. Missing helpers or any argument fail closed. All IDs,
responses, authorizations and private directories are synthetic. The generated
definition is **not** a safe deployment template.

The runner projects only the normalized synthetic slot proof used by these
fixtures into a simulation-only `Slot` subclass before invoking the unchanged
shared `classify()` rules. It still checks account and subscription identity,
integer quantities, exclusivity, used/free occupancy, sole package/network
entries and exact attachment state. The projection accepts only the fixture's
opaque normalized package link, singleton UUID-only normalized network entry,
and TEST-NET-1 address; these are not provider wire schemas or evidence. It
must not be reused by a live adapter. Real provider-wire proof remains subject
to the shared production `Slot.usable()` policy and separately reviewed
normalization; this projection grants no live authorization.

## What is exercised

* One slot per approved type, not a tier inferred from the discovery list.
  `classify(View, Evidence, at)` must return `reuse` for that slot, the
  exact IPv4 and VLAN. Only a sole, exclusive, nonrenewing, active unit of
  each is modeled. Busy, partial, ambiguous and bundled-only proofs need
  separate review. The synthetic approval binds the exact fresh snapshot,
  account, scope, slot, pair, isolation reference, expiry, nonce and zero
  additional EUR. A pin or package name alone does not confer authority.
* The SDK prepares the fixed modern routes. The session has no adapters;
  it terminates calls in memory. Only a TEST-NET-1 address is allowed. The
  [documented create shape](https://docs.cloudsigma.com/en/latest/virtualrouters.html#minimal-working-configuration)
  is adapted to one isolated LAN, DHCP off, one WAN, NAT and VPN off, no
  aliases, extra services, servers or traffic. **The example firewall state
  does not establish containment.** No start, update, rebind, member or
  subscription actions. A stopped-only result can be cleaned but cannot pass.
* One directory lock covers the batch. Intent, accepted identity, stop,
  delete and release markers use the entitlement helper's exclusive 0600
  creation and file/directory fsync. Separate store from procurement. Only
  the fixture creates and later removes temporary stores. No resume from a
  nonempty store. No write replay. Reads are bounded to four ticks per wait,
  at most 72 dispatches and 120 monotonic seconds per type, a 90-second
  create admission window and 120 seconds of grant margin. Synthetic ticks
  are not live polling or rate-limit qualification.
* Require a singleton 201 and independently recheck SDK profile, catalogue,
  sole router list, ownership, binding, unchanged configuration, no HA,
  occupancy delta and both attachments. Require started, registered, in sync,
  equal positive integer versions, no jobs/errors, and expected resource and
  capability projections. A known failed sync or qualified pending capability
  response does not pass; clean only on fresh, stable custody. Stop once
  (202), recheck stopped before one delete (202/204), corroborate SDK and
  independent model 404 with strict absence evidence, require empty collection,
  recovered slot and both detached before the next grant. Any unresolved
  evidence ends the batch. Do not adopt by name or cancel the allocations.

## Missing before any empirical run

The [package](https://docs.cloudsigma.com/en/latest/virtualrouters_packages.html),
[HA](https://docs.cloudsigma.com/en/latest/virtualrouters_ha.html), and
[lifecycle](virtual-router-lifecycle.md) guides do not certify the fixture's
wire shapes. The simulation models disabled HA only. It cannot prove any of:

1. A separately authorized, exclusive, foreground operator (never CI or cron),
   independently pinned NEXT account, revision/wheel, time, scope, additional
   cost ceiling, unspent grant, recovery owner and durable custody store.
2. Actual nonempty slot/quantity and subscription joins, active coverage,
   bundle and allocation ownership, no other uses, reservations or grants,
   and authoritative attachment and release evidence for this exact pair.
3. Explicit WAN/possible autostart approval and independent enforced isolation
   **before** creation, including ingress, egress, management, HA and absence
   of customer workloads. The public guide requires an assigned public WAN;
   there is no verified disconnected substitute. If containment or incidental
   costs cannot be established, do not provision even a prepaid router.
4. Reviewed raw-to-normalized projections for created identity, child UUIDs,
   profile/owner/binding, configuration, jobs/status, capabilities, HA,
   action acknowledgments and paired positive absence. The synthetic catalogue
   has opaque links; `Evidence` carries normalized occupancy separately.
5. A separately reviewed single-send live adapter, fresh inventory under
   exclusion, deadlines and pacing, strict framing, no redirects, cookies,
   proxies, hooks, retries or sensitive output. Recover ambiguous results by
   authorized read-only reconciliation, never by replay or automatic unlock.

Keep the live gate closed until all of these are established. Sync is not
proof of connectivity and this exercise must never generate probe traffic.
