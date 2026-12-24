# Resumable upload recovery

`cloudsigma.resumable_upload.Upload` accepts `request_timeout` (30 seconds),
`max_attempts` (3 total rounds per chunk), `retry_delay` (0.25 seconds),
`deadline` (an absolute `time.monotonic()` value), and `cancel_event`
(a caller-owned `threading.Event`). Each round starts with a GET using the
same drive and chunk identity. The existing SDK contract treats any 2xx
(including 204) as present. Only 404 permits an initial POST. Other probe
statuses, including redirects, fail without sending bytes. Chunk errors omit
response bodies. Neither GET nor POST follows redirects.

### Authentication and transport

Set `generic_client_kwargs` on `Upload` to select `login_method="basic"`
(the default unless configured otherwise) or `"none"`. Basic uses the
explicit username/password or the configured values when omitted. `"none"`
sends neither Basic credentials nor a login request, even when a config file
contains credentials. This does not grant access to protected drives.
Provisioning, size lookup and chunk requests use the selected mode.

Session login (including OTP), Digest, a custom configured client, a borrowed
`session` and `trust_env=True` are unsupported: construction raises `ValueError`
before login or drive creation. These options can introduce challenge replays,
ambient credentials or shared mutable state. Do not downgrade authentication
to work around this restriction. Explicit `proxies` are honored. Each chunk
request uses a fresh SDK-owned session without environment or `.netrc` lookup.
An already set cancellation event or expired deadline raises `UploadError`
at construction; cancellation and deadlines are checked again before provisioning.

### Recovery

Timeouts and connection failures consume the attempt budget. Waits use
random jitter between zero and `retry_delay * attempt`. After an ambiguous
POST, subsequent rounds **only probe**. A positive probe resolves the
uncertainty; a 404 does not prove the first write is no longer in flight.
No automatic second POST is made. Check the drive before explicitly calling
`retry()` or resuming with the same drive UUID, unchanged image and chunk
size. A new attempt rebuilds the work queue and resets progress. If the
caller cancelled, clear its event before retrying and renew any expired deadline.

### Legacy chunk links

`Drive.get_upload_chunk_link()` is an authenticated API operation. Treat the
returned short-lived link as a secret. `Drive.upload_chunk()` posts the bytes
once, with the client's finite `timeout` and a fresh, unauthenticated session.
It does not inherit credentials, cookies, proxies or retry adapters. It returns
the raw response, including 3xx without following the redirect. Check for a
2xx status explicitly; a timeout or disconnect can mean the write succeeded.
Reconcile with the provider before sending again.

The separate `cloudsigma.upload_client.CSUploader` uses the legacy chunk-link
protocol, not resumable multipart. HTTP 416 on link lookup still skips an
existing chunk. Failed sends are never requeued. Its urllib requests have a
30-second timeout and refuse redirects. The CLI prompts without echo when
`-p/--password` is omitted. Avoid passing secrets via shell arguments.

Both uploaders check cancellation and deadlines before starting work and
join workers on exit. Deadlines cap individual chunk request timeouts;
`Upload` drive initialization and size lookup retain the generic client's
own timeout. Neither cancellation nor a deadline interrupts a blocking call;
socket timeouts are not hard wall-clock limits. These contracts are verified
with offline fixtures, not a live guarantee of provider idempotency.
