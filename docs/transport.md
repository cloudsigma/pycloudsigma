# HTTP transport retries

`GenericClient` keeps its legacy one-attempt behavior by default. Applications
may opt into bounded GET retries with `retry_attempts` (total attempts, default
1) and `retry_time_budget` (seconds, default 30). Only GET and GET-raw are
eligible; 429, 502, 503, 504 and `ConnectTimeout` failures are
transient. Per-attempt request timeouts are limited by the remaining budget.
Backoff uses exponential full jitter, capped at two seconds. A valid
`Retry-After` delta or HTTP date is honored up to ten seconds, subject to the
remaining budget. Longer waits return the HTTP error immediately rather than
retrying early. The budget limits retry scheduling and individual connect/read
timeouts, not the wall time of an in-flight request. Invalid headers use jitter. Read timeouts and other transport
exceptions are deliberately not retried because the request may have been
transmitted. Requests carrying explicit OTPs bypass retries. Writes, login, and Digest's existing challenge handling are
not changed. No retry details, URLs, credentials or response bodies are logged.

Explicit endpoint and credential values override configuration, including empty
strings. `login_method='none'` needs no configured credentials. Basic, Digest,
and session modes require both username and password and report a targeted
`ValueError` if absent. Endpoint remains required from argument or config.
