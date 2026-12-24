# Collection reads, discovery and acknowledgments

```python
from cloudsigma.resource import Accounts, Server

servers = Server()  # configured API endpoint and credentials
for page in servers.iter_pages({'fields': 'uuid,name'}, limit=50, max_pages=20):
    consume(page['meta'], page['objects'])
for server in servers.iter_items(detail=True, offset=10, limit=25):
    inspect_server(server)
methods = servers.options()
```

[Pagination](https://docs.cloudsigma.com/en/latest/pagination.html) is opt-in.
`list`, `list_detail`, `list_raw` and `list_detail_raw` still make one logical
GET and default to `limit=0`. Iterators use positive `limit` and `max_pages`
(both default 100) and zero-based `offset` (default 0); pass these separately
from filters. Each page keeps its envelope. The offset advances by actual item
count even under server caps, stopping at `meta.total_count`. Links are never
followed. A nonempty page extending past `meta.total_count` raises before any
item from that page is yielded. Empty pages at or beyond the end are valid.
Missing or inconsistent offsets, invalid counts, oversized pages,
empty pages before the end, identical repeated page contents (including
indistinguishable projections), and exhaustion before completion raise
`ApiClientError`. Include UUIDs in projections. Stop iterating to avoid further
reads. This is not a snapshot, byte limit or overall timeout; changing results
may skip or duplicate items. Per-GET retry settings still apply.

[OPTIONS](https://docs.cloudsigma.com/en/latest/general.html#request-methods)
uses the configured client authentication and origin checks. `servers.options()`
or `servers.c.options('/servers/')` returns a tuple from `Allow` or, if absent,
the documented comma-separated body. Empty discovery returns `()`; advertised
methods are not proof of permission.

```python
# Configure Accounts with the service's own authentication first.
accounts = Accounts()
result = accounts.check_login_with_return_uuid(user_email, user_password)
```

The [service action](https://docs.cloudsigma.com/en/latest/accounts.html#login-logout)
sends the supplied user credentials in a JSON POST, not the URL. The example
says empty HTTP 200 (`None`); any JSON is returned intact without assuming a UUID
field or logging in as that user. Use HTTPS. Never log credentials, responses,
exceptions containing provider data, or prepared requests; custom hooks and
`client.resp` can access sensitive material. On 401 this service check omits
provider text and exposes the correlation header as `AuthError.response_request_id`
(`None` if missing, nonprintable or containing the supplied password).

For ordinary API operations an exactly empty 202 or 204 returns `None`; 202 means accepted, not completed.
Check `servers.c.resp.status_code` and response headers before the next request.
Nonempty 202 uses normal JSON decoding. Malformed JSON and ordinary empty
200/201 still raise decoder errors, now with `status_code` and `request_id`.
Session login and the account acknowledgment helpers still reject empty 202;
acceptance is not confirmation of authentication. No polling or SDK retry of
writes is added.
