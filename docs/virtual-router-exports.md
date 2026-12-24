# Modern router reporting and private downloads

Use `cloudsigma.virtual_router.VirtualRouter` with your configured HTTPS API
endpoint and credentials. This does not change legacy `VirtualRouters`.
The [traffic reporting guide](https://docs.cloudsigma.com/en/latest/virtualrouters_traffic_reporting.html)
describes retained records, not necessarily live capture or all forwarded traffic.

```python
from cloudsigma.virtual_router import VirtualRouter

routers = VirtualRouter(timeout=(5, 30))  # connect and read inactivity, seconds
settings = routers.traffic_reporting(router_id)
summary = routers.traffic_summary(router_id, since="2026-10-01T00:00:00Z", top=10)
page = routers.traffic_events(router_id, after=0, limit=200, source="tls")
```

`since` and `until` take timezone-qualified ISO timestamps; `top` is 1–50.
`traffic_events` returns the complete JSON page, including `next_cursor`,
`has_more` and any gap fields. Check `cursor_gap` before ingestion; advance
`after` only after a successful durable write. Keep the same filters across
pages: `source` (`appid`, `domain`, `connection`, `tls`), `application`,
`action` (`blocked`, `allowed`, `observed`, `unknown`). `limit` is 1–1,000.

JSON, CSV and NDJSON reject `next_cursor < after` even on the last page.
Keep your previous checkpoint on error. An empty terminal page may return the
same cursor; `has_more=true` always requires an advance.

To **change** collection or retention, review the latest settings first.
Pass the returned revision explicitly. A 409 `TRAFFIC_RETENTION_CONFLICT`
raises `ClientError`; re-read and review instead of blindly resubmitting.

```python
updated = routers.update_traffic_reporting(
    router_id, expected_revision=settings["revision"], enabled=True,
    retention_days=7, max_events=10000,  # 1–30 days, 1,000–100,000 events
)
```

## One bounded export page at a time

CSV and NDJSON have the same filters. `TrafficExport.data` is the original
bytes, not a decoded string. `next_cursor`, `has_more`, `cursor_gap` and
`source_gaps` are parsed from `X-Next-Cursor`, `X-Has-More`, `X-Cursor-Gap`
and `X-Source-Gaps`. Missing or malformed headers fail closed. Use a finite
page budget. The functions below are application callbacks; implement
idempotent ingestion and persist a checkpoint only after success.

```python
after = load_checkpoint(default=0)
for _ in range(10):
    page = routers.export_traffic_events(
        router_id, format="ndjson", after=after, limit=200, max_bytes=4 * 1024**2,
    )
    if page.cursor_gap or page.source_gaps:
        raise RuntimeError("Review retention and source gaps before continuing")
    ingest_privately(page.data)  # or use format="csv" and parse each page separately
    save_checkpoint(page.next_cursor)
    after = page.next_cursor
    if not page.has_more:
        break
```

## OpenVPN owner download

The [OpenVPN guide](https://docs.cloudsigma.com/en/latest/virtualrouters_openvpn.html)
requires a started router, OpenVPN enabled, and matching desired/applied
versions of at least 1. This is a router-scoped attachment, not a user URL.
Do not print, log, commit or share the profile. Use a trusted private directory
and a new file, never the filename from the response. On POSIX:

```python
import os

profile = routers.download_openvpn_profile(router_id, max_bytes=1024**2)
fd = os.open(private_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
with os.fdopen(fd, "wb") as out:
    out.write(profile)
```

Both download methods require authenticated HTTPS, use the client's explicit
connect/read timeout (not a total deadline), and bypass JSON retries and
response logging/callbacks. Digest may first negotiate a challenge. No
redirects or automatic partial retries. A complete page is streamed into
memory up to `max_bytes` and validated **before** return. Allow extra memory
for decoding and parsing. HTTP 200 and identity encoding are required; SDK
media policy accepts `text/csv`, `application/x-ndjson` or `application/ndjson`
as appropriate, and `application/x-openvpn-profile` for profiles. The SDK
checks UTF-8 syntax, CSV column counts, NDJSON object records, or an OpenVPN
client directive, not full event schema or certificate validity. A short
advertised length or interrupted stream raises `ApiClientError`; without a
length or independent checksum, a syntactically complete early EOF may not be
detectable. Inspect `status_code` on HTTP refusal (e.g. 409 not ready or
503 unavailable). Never advance a checkpoint on failure.
