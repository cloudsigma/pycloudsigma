# Offline field-contract checks

[The extended tests](../tests_extended/test_field_contracts.py) call installed SDK
methods with **synthetic** responses. For each call, `wire` matches the bound
method to the current [operation row](../api_contract/operations.csv), spies on
that method (including calls from iterators), and inspects the prepared Requests
verb, origin/path, query pairs, body and dispatch count at the adapter. The
adapter never sends traffic. For selected paths `observed` also checks the
operation's joined [pinned example fields](../api_contract/contract.json).
An observed type is not a requirement; no field-verification or live-coverage
counts in that inventory are changed.

| Operation and SDK binding | Selected assertions |
| --- | --- |
| `GET /servers/` · `Server.list_raw` | `iter_pages` advances from offset 2 to 3 after one entry despite limit 2; preserve each server's owner and stop at the total. |
| `GET /servers/{id}/` · `Server.get` | Read two drive attachments, select the second `drives[*].drive.uuid` as the parent for the synthetic snapshot. |
| `POST /snapshots/` · `Snapshot.create_definition` | Bare `drive`, `name`, `meta` JSON, not an `objects` wrapper; unwrap the one-object response, distinguish child and parent. Check 403/404/409/429/503 and malformed 201 JSON, including request ID and one dispatch with GET retries enabled. |
| `GET /snapshots/{id}/` · `Snapshot.get` | Read by the returned child ID, compare drive and owner references, retain explicit null. |
| `GET /snapshots/detail/` · `Snapshot.list_detail_raw` | `iter_items(detail=True)` carries the drive filter through offsets 1 and 3; check parents and absent/null/integer-zero values. Invalid second-page container, offset or total must fail before an item escapes. A 401/403 on page two is not an empty page. |
| `POST /subscriptioncalculator/` · `SubscriptionCalculator.calculate_raw` | Exact definitions envelope and independent aggregate/item prices. The pinned example has **strings** at both levels. A separate numeric probe checks high-precision request serialization and `Decimal` decoding on all three prices without recomputing the total. No purchase. |
| `GET /virtual_routers/` · `VirtualRouter.list_raw` and `GET /virtual_routers/{id}/` · `VirtualRouter.get` | Feed the listed ID into the detail request and check nested false, null, address and extension values. |
| `GET /virtual_routers/packages/` · `VirtualRouter.packages` | Keep a synthetic price string, boolean availability, large integer slot reference and envelope revision. |

The example links check selected paths on server detail, snapshot creation and
filtered detail, and calculator output. Router fields, fractional quote inputs,
relationships between calls, offsets, omissions, error statuses and all sample
values are test choices, not provider assertions. These checks do not imply a
schema, entitlement, lifecycle state, pricing rule, consistent live ordering,
exactly-once delivery, or coverage of all 175 current operations. See also
[resource bodies](resource-contracts.md) and [price envelopes](price-envelopes.md).

## Run and extend

From the repository root, in the installed-wheel environment used by offline CI:

```sh
python -I -B ci/validate_api_contract.py
python -I -B ci/run_offline.py
python -I -B ci/run_extended.py
```

The baseline remains exactly 507 tests. The extended entry point checks that
Python socket operations are denied before loading the SDK and discovering
`tests_extended/`. This in-process guard is not a subprocess sandbox. Keep new
tests offline and deterministic. Add a `test_*.py` module under `tests_extended/`
and review each new test before adding **one exact unittest ID per line** to
[`ci/extended-tests.txt`](../ci/extended-tests.txt), for example
`test_field_contracts.FieldContractTests.test_calculator_string_prices_stay_strings`.
Use no `tests_extended.` prefix, comments or blank lines. Keep entries sorted
for review. Run both commands again and inspect the roster diff with the tests.
Missing, extra and duplicate IDs fail; every ID must run and pass once, with no
skips or expected failures. There is no automatic roster update.

## Additional ACL, scheduler, network and remote-snapshot fields

[`test_extended_resource_fields.py`](../tests_extended/test_extended_resource_fields.py)
adds five exact rostered cases at the installed SDK's real Requests adapter. It
checks `Acls.list_raw` against `GET /acls/`; `BackupScheduler.list_raw/get`
against `GET /backupschedulers/` and `GET /backupschedulers/{id}/`; `IP` and
`VLAN.list_detail_raw` against `GET /ips/detail/` and `GET /vlans/detail/`;
and `RemoteSnapshot.list_detail_raw/get/create_definition` against the
`/remotesnapshots/` routes. A separate local `Snapshot.create_definition` call
confirms the local path is distinct, not a fallback. Every test uses fabricated
identifiers and payload values and an adapter that returns synthetic responses;
none contacts a provider.

Assertions cover ACL grantee `resource_uri` object (including its nested URI
and UUID), rule permission and owner linkage; scheduler summary-to-singleton
identity, schedule subobjects, retention rule quantity/time option zero,
timezone and boolean values; IP/VLAN owner and subscription linkage, null IP
server and VLAN bottom tag, empty nameservers/tags and a populated server
relationship; and remote snapshot drive association, allocated-size zero,
false metadata, empty tags, filtered page query, and declared endpoint path.
Remote snapshot mutation error classes (403/409/429/503) must surface after one
adapter send with request ID retained; this is no replay guarantee for these
synthetic cases, not a statement of provider acceptance.

The field values are independent synthetic variants. In particular zero, false,
empty arrays, null, and omitted keys are distinct JSON states; tests do not
promote them to required API values. The SDK returns decoded JSON structures,
not model objects, so assertions are about preservation and request routing.
Pinned example/contract records remain the source of observed documented field
shapes. Remote snapshot examples reuse local snapshot payloads; the endpoint
checks here only establish the SDK binding/path and field preservation, not
remote-resource equivalence or server-side acceptance. Permission, quota and
rate-limit behavior is covered only by synthetic HTTP errors where listed;
there are no live ACL, scheduler, IP/VLAN, or remote snapshot writes or reads.
