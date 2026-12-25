# Synthetic field evidence ledger

`api_contract/field_evidence.json` is an additive ledger, separate from the
historical field extraction and generated contract. Each row names one current
operation, exact JSON `field_path` and `field_id`, a checked-in documented
fixture ID, and the rostered installed-SDK assertion that exercises it. The
ledger test rejects stale field/fixture references and duplicate operation/leaf
pairs. Fixture hashes are checked; fixture bodies are not used as purported
live data. Tests use independent synthetic, privacy-safe responses so false,
null, zero, and omission can be intentionally distinguished.

The five tests cover 16 unique operation+leaf pairs across current usage,
locations, subscriptions, and pricing. At the real Requests adapter boundary
they check SDK binding, verb, exact URL/query, one dispatch, and returned leaf
values/types. The samples include nested usage counts, location identifiers and
page metadata, nullable/false subscription state and a string amount used only as a documented synthetic example (not a statement about NEXT's actual amount type), and
pricing zero-versus-string projections. Run them through `ci/run_extended.py`;
all are rostered in `ci/extended-tests.txt`.

This is selected evidence, not completeness: the older extraction remains a
documentation snapshot, with its known gaps and non-authoritative examples.
The ledger has no `LIVE`/provider-success assertion. It does not establish
requiredness, writability, server-side filtering, pagination behavior, schema,
permissions, or resource lifecycle. To extend it, review a current operation
and its pinned documentation fixture, assert a meaningful leaf through the
installed SDK (not an SDK-method mock), record exact IDs and test ID, then run
the extended/offline, packaging, contract, lint, and compatibility checks.
Do not infer support from an unjoined field, synthesize undocumented response
shapes as published facts, or turn fixture presence into live evidence.
