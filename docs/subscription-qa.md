# NEXT subscription QA (operator only)

**Only `purchase SKU` can spend money.** It can create one subscription on the
pinned NEXT account. It cannot change existing subscriptions, enable renewal,
create routers or attach networks. Do not run this CLI from a workflow, schedule,
release check or automatic repair. The installed-SDK tests simulate a provider;
they do not establish stock, actual charges, grant shapes or activation.

## Reproduce without access or spend

In a clean checkout with the matching interpreter's hash-locked CI dependencies
and the reviewed wheel installed (not an editable install):

```sh
python -IB ci/manual_subscriptions.py
python -IB ci/run_offline.py
python -IB ci/run_extended.py
python -IB ci/run_subscription_tests.py
```

The first command does nothing external. The other commands deny sockets before
SDK import. The last checks a separate explicit roster, `ci/subscription-tests.txt`,
against `tests_extended/subscription_cases.py` and every individual success. It
mocks the HTTP adapter, not the SDK methods or prepared request guard. It uses
fictional inventory, money, credentials, network identifiers and grant evidence.
Only the socket-denied synthetic harness joins ordinary offline CI. The baseline
and extended discovery/rosters do not change. No workflow invokes the operator.

## Boundary for a separately approved operator

Only a dedicated, exclusive NEXT account and one trusted POSIX workstation are in
scope. Stop if another operator, hosted job, credential holder or pending billing
operation might overlap. Verify the reviewed checkout and installed wheel, and
independently pin the custodian's QA UUID and login. Profile self-discovery is not
a pin. The CLI requires both a privately entered independent UUID and the same
canonical UUID in the pre-enrolled campaign `qa-account.pin` (regular file,
0600, single link, 0700 owned directory outside the checkout, no symlinks).
Enrollment is a separate operator process; the CLI never creates a pin.
Use a foreground private terminal, no transcript, with `python -IB`, an
empty environment except PATH, TERM and locale, no effective SDK config, no MFA
challenge/replay, and no secret in arguments or environment. A private persistent
`~/.next-subscription-qa` directory must already exist (actual passwd home, mode
0700, local filesystem with flock and fsync). Never replace, rotate or clear this
store. If it is lost, moved, corrupted or shared across machines, stop and
reconcile with the custodian. The directory lock cannot serialize other clients.

`manual_subscriptions.py` with no arguments is offline. Under **separate live
read authorization**, `plan` requests profile, balance, virtual router catalogue
and summaries, all and nonexpired subscriptions, IPs and VLANs. `quote SKU`
additionally requires explicit calculator permission and a one-request EUR
ceiling. It can send one calculator POST for a confirmed gap, not a purchase.
`once SKU` is retired and always refuses before credentials. `plan` and `quote`
never infer reusable capacity from an unverified grant. `reserve-view SKU` reads
a full inventory under the journal lock and prints a private digest and labels
for candidate bindings. It never writes an approval, submits an order or
certifies isolation. Keep its output private. Only proceed on the following
independently reviewed evidence; there is no force switch:

- The fixed campaign in `ci/subscription_campaign.py` is calculator evidence,
  not spending authority. It requires the reviewed UTC billing day, a start
  rounded down to the minute plus five minutes on that same day, and the final
  microsecond before the next calendar-month anniversary. No clamping, backdating,
  `period`, noon rounding, partial stub or elapsed-month assumption. Requalify
  the campaign, date pair, custody, prices and budget before changing them.
  The calculator must echo both submitted Z instants as exact unzoned UTC wall
  strings, exact elapsed duration, `inactive`, one unit, false renewal, no
  bundle/contract/cancellation or discount. Zero-discount field values still
  need verification; observed field types alone do not prove them. Compare
  singleton and total as Decimal (up to 20 decimal places), exact per-SKU prices,
  operator ceiling, cumulative journal cap and balance. A simulation is not
  evidence of an actual charge, stock or activation.
- Independently verified adapter from live nonempty joins to `Evidence` in
  `ci/subscription_plan.py`. Empty arrays do not establish these schemas. For
  each exact grant verify account and location, positive subscription ID distinct
  from UUID, amount = used + free, owner/exclusive isolation, no competing
  attachment, alias, reservation or successor. For IPv4 require a public address;
  for VLAN a canonical UUID. Verify both directions of the allocation link,
  server and router usage, no grants, and custodian-approved disposable scope.
  `project` accepts an independent account- and snapshot-bound `Review` only.
  It checks the candidate package `id`, `amount`, `used_quantity`,
  `available_quantity` join and network `owner.uuid`, `subscription.id`,
  `is_bundled`, empty grantees, null IP server or empty VLAN servers. These
  nonempty shapes are synthetic prerequisites, not claims about NEXT. A
  summary missing evidence cannot stand in for independently authorized detail.
  A private reservation supplies the independent review. `Slot` is a normalized proof. No nonempty
  router occupancy adapter exists; router presence blocks this path.
- Exact included benefits (including explicitly none), binding, nonrenewal,
  transferability, sale eligibility for this account and the independent creation
  receipt/activation contract. No SKU inference by prefixes. Unknown unrelated
  products, eligibility drift or a new package require review. Current mappings:
  `basic_s` → `vrouter_basic_s`, `basic_m` → `vrouter_basic_m`, `basic_l` →
  `vrouter_basic_l`. Shared dependencies are `ip` and `vlan` only.

## Read-only grant observations (no authorization)

`ci/subscription_observation.py` is an isolated pure classifier for sanitized,
already-observed records. It makes no SDK calls and is deliberately not imported
by the order/admission path. Its labels describe only visible facts and never
mean permission to order, attach, renew, infer parent/child semantics, or certify
isolation/custody. `no-visible-match` is not `missing` evidence and never grants
order authority. Keep it separate from the reviewed `Evidence`/`Slot` pipeline.

Provider observations vary by endpoint and timing. A package slot used in the
current active observation had a specific 17-field contract: identity/resource,
renewal and availability flags/reason, offering and five policy dictionaries,
three quantities, and expiry. The observer requires that exact field set and
expected resource, a positive exact integer ID (not bool), explicit subscription
status, well-typed flags, a usable link with no unavailable reason, and exact
integer amount/used/available arithmetic (Python booleans are rejected). Same-
cardinality unknown fields, missing fields, or SKU drift are holds. Expiry is
observational only; a separately authorized join must compare it with the
request, including the provider's millisecond-truncated package-link timestamp.
Do not copy private IDs or values into fixtures. An inactive or scheduled row
with a free link is a hold, not a gap: wait for a separately authorized read;
never re-purchase because activation appears delayed. Expired, full,
inconsistent, unknown-status, duplicate, or unrecognized shapes are not order
instructions.

IP and VLAN summaries have distinct exact shapes: IP has `server`,
`vmware_server`, `virtual_router`, `alias_servers` and
`alias_attachment_count` (not `servers`); VLAN has `servers` and
`virtual_routers` (not `server`). Both require owner/location/target identity
joins to detail; never pair detail by array position. The observer requires
canonical resource and hidden-child URIs, exact detail fields, owner match,
empty grantees and attachments, and one well-shaped pool dictionary. A detailed
owned allocation observed with `is_bundled=true`, hidden child detail, and a
nonempty allocation-pool summary is still a bundled observation; no standalone
purchase can be inferred. A child-detail 404 does not establish absence,
renewal behavior, parentage, or transferability. Duplicate resources/children,
wrong owner or location, unknown bundle state, malformed pool, grantees,
attachment, unsupported child state, and alias/router use remain holds. Even an
explicitly unbundled observation is not attachment authority. Provider-specific
facts and synthetic fixtures must not be conflated; current provider facts are
summarized in the private dated report, not encoded as realistic identifiers
here.

## Non-target resources

The NEXT price catalogue distinguishes `intel_cpu`, `intel_mem`, `obj_nvme`,
`obj_traffic` and `bandwidth_50` from all three router slots, `ip` and `vlan`.
Only exact matches to reviewed compute, storage or traffic products are
non-targets. A non-target row must still be active, with no allocated object
and no descendants. Its price or existence never establishes a free router,
stock, included benefits or permission to buy. Unexplained package links,
IP/VLAN allocations and any unreviewed product still block a purchase.
Do not infer equivalence from a common prefix, a unit or a similar tier.

## Private one-order reservation

An independent custodian must verify the live package and configuration,
stock, absence of bundled benefits (including hidden children), exclusive use,
exact existing grants and account identity. An empty list, `purchase_allowed`,
a price or an absent field alone is **not** this evidence. Stop if unavailable.
The custodian must not issue a reservation for an existing, ambiguous or busy
entitlement. Reuse verified free capacity; no automatic replacement or top-up.

Only after that review, supply `<SKU>.reservation` beside `qa-account.pin`, not
in the order ledger. Use an owned, single-link regular file, mode 0600, JSON
object with exactly the following fields (never put actual values in Git or logs):

- `origin` = `https://next.cloudsigma.com/api/2.0/`, `account` = enrolled UUID,
  `sku` = one exact resource, `inventory` = independently reviewed snapshot
  digest, `issued` and `until` = integer UTC Unix seconds on the approved
  campaign (at most 300 seconds; start inclusive, expiry exclusive).
- `day` and `last` = exact ISO dates; `price` and `cap` = exact EUR strings
  from the reviewed campaign. `quantity` = integer 1, `renew` = false,
  `exclusive` and `network_after_grants` = true. `scope` =
  `next:one-unbundled-unit:hold-on-any-extra-allocation`.
- `stock` = array containing just this SKU. `isolated` = object mapping **each**
  independently verified existing target SKU to an array of decimal ID string,
  canonical subscription UUID, allocated address/VLAN UUID or null, and false
  (unbundled). Use an empty object only when there are no existing targets.
  `includes` = object mapping the ordered SKU and every isolated SKU to an
  explicitly reviewed empty array. An unknown benefit is not an empty array.
  This narrow campaign does not transact against unresolved or bundled inventory.

`purchase SKU` rechecks the private pin and reservation before login and the
reservation at approval, before writing intent and at the prepared send. Confirm
the printed digest only after verifying the exact quote, account, inventory,
term, prior charges and exclusive lease. A local file is not a distributed lock:
exclude other operators and hosted runs until post-activation review finishes.
The deadline governs dispatch; later observation cannot authorize a second send.
No automatic payment is scheduled. The cap controls what the client will submit,
not provider-side price enforcement. Any amount discrepancy is an incident.

## Decision and recovery contract

Read each type separately in the returned mapping. `reuse` means one proven
active free slot with over two hours of coverage; it does not authorize attachment.
`unavailable`, `hold` and missing evidence are not invitations to buy. `missing`
requires complete inventory with no possible active/pending match, no residual
links, or only verified expired history. Existing renewal settings are untouched.
Exact unfiltered and nonexpired pages must agree; 10 pages of 100 maximum per
collection, no continuation URLs, no duplicate identities. Unknown shapes or
conflicting evidence can stop the entire run. The output is SKU/state only plus
validated quote price/expiry. Never paste private evidence into logs or issues.

The one-shot engine allows **one unit of one SKU** per new explicit approval.
No batch, fallback or standing budget. Reproject after each router. Delay shared
standalones until all eligible routers are reusable; no duplicate purchase of a
bundled allocation, even after expiry. Bind account, fixed origin, snapshot,
proof, exact definition, inclusions, quote, EUR price/ceiling and deadline into a
single confirmation digest. Reject drift or age ≥90 s. Persist private intent
(0600) before the sole Basic SDK `create_raw` send. No redirects, proxies, cookies,
Digest, automatic retries, configuration fallback or live credentials in tests.

A 201 alone is not active. A supplied `Location` is evidence only, never a
request target. It must appear exactly once, only on the creation 201, and
match the receipt's numeric subscription ID and `resource_uri` as the exact
API path or its fixed NEXT HTTPS URL. Unknown hosts, alternate IDs, extra query
strings and redirects are not accepted. A network allocation with a VMware
server or a nonempty allocation pool is not an isolated test resource.
Require a distinct new identity and exactly the
approved grants, unchanged prior rows, matching independent read, price and
balance delta, correct expiry, actual free entitlement and false renewal on each
grant. A matching inactive/scheduled receipt can only create an accepted
marker. Wait once until start plus five seconds if early, then read the complete
inventory once, finishing no later than start plus 90 seconds. No polling retry. `accepted-hold`, `ambiguous`, interruption,
missing confirmation or any unexpected effect freezes further writes. Reruns
read inventory and cross-check the durable record; they never adopt an ambiguous
charge or replay a prior intent. Preserve the private store, privately correlate
with billing and the custodian, and arrange manual renewal/expiry verification.
No-match-yet does not clear a hold. No toggle, cancellation or recovery write.
Separate exposure, operation and cleanup authority is required for lifecycle QA.


## Cold-start review boundary

1. First seek a non-purchasing provider fixture for the actual grant/receipt,
   discount fields, network children, and stock/inclusion contracts. Verify the
   campaign, enrollment and exclusive account before any independently authorized
   reads. A healthy empty dashboard is insufficient.
2. If a funded observation is indispensable, separately review and authorize
   **only one missing Basic S**, no standalone, no second tier or fallback.
   Require confirmed sale, stock, owner, exact inclusions (including none), no
   competing use and full spend controls. Without those proofs, stop. A reviewed
   `purchase vrouter_basic_s` operation requires the locked journal, fresh quote,
   second identical inventory, private reservation, explicit challenge and one
   send. Observe just the receipt and bounded independent postread;
   freeze after observation for review before any other order.
3. Compare all statuses, balance, grant identity and expiry, package quantities,
   IP and VLAN deltas including children absent from subscription listings.
   An unjoined child, unknown reverse link or uncertain allocation is a global
   hold, never a missing standalone. Require actual ownership, isolation,
   parent/transferability and nonrenewal evidence before any reuse.
4. Under separate read approval `reconcile` reads a single unresolved intent
   in the same store and one fresh inventory. It reports only a coarse hold,
   always exits nonzero, never modifies markers or submits anything. Even a
   matched active row does not establish a safe grant set or release the hold.
