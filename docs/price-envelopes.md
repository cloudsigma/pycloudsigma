# Subscription totals and line items

For a **quote**, use a configured `SubscriptionCalculator` instance:

```python
quote = calculator.calculate_raw(definitions)
total = quote['price']
items = quote['objects']
```

For an intentional **purchase**, `Subscriptions.create_raw(definitions)` posts
once through the SDK to `/subscriptions/`. Do not use it for a quote. The
calculator posts to `/subscriptioncalculator/` instead. Both accept the same
definitions as `create()` (one dict, a list or tuple, or an existing `objects`
envelope), optional `query_params`, and keyword-only `otp`.

`GenericClient.post_raw()` returns decoded JSON rather than bytes. It preserves
extra fields, empty and single-item lists, zero totals, and any difference
between the aggregate and individual prices. It does not compute missing totals
or validate the provider's schema. Fractional JSON numbers decode as
`decimal.Decimal` throughout the response; integers and strings retain their
types. Use a Decimal-aware encoder such as `simplejson` when reserializing.
Existing `create()`, `get_price()` (single item price), and GET decoding are
unchanged.

Normal authentication, timeout, redirect refusal and HTTP errors still apply.
The SDK's GET retry policy never retries these POSTs. A single SDK dispatch is
not an exactly-once delivery guarantee (for example, Digest can negotiate an
authentication challenge). After a timeout or ambiguous response, verify the
purchase independently before considering another request. Offline fixtures
exercise wire and decoding behavior only; no live purchase was made.
