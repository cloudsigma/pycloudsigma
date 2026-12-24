# Resumable upload recovery

`cloudsigma.resumable_upload.Upload` accepts `request_timeout` (30 seconds),
`max_attempts` (3 total rounds per chunk), `retry_delay` (0.25 seconds),
`deadline` (an absolute `time.monotonic()` value), and `cancel_event`
(a caller-owned `threading.Event`). Each round starts with a GET using the
same drive and chunk identity. The existing SDK contract treats any 2xx
(including 204) as present. Only 404 permits an initial POST. Other probe
statuses, including redirects, fail without sending bytes. Chunk errors omit
response bodies. Neither GET nor POST follows redirects.

Timeouts and connection failures consume the attempt budget. Waits use
random jitter between zero and `retry_delay * attempt`. After an ambiguous
POST, subsequent rounds **only probe**. A positive probe resolves the
uncertainty; a 404 does not prove the first write is no longer in flight.
No automatic second POST is made. Check the drive before explicitly calling
`retry()` or resuming with the same drive UUID, unchanged image and chunk
size. A new attempt rebuilds the work queue and resets progress. If the
caller cancelled, clear its event before retrying and renew any expired deadline.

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
