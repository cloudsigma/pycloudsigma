# Direct raw drive upload

This opt-in API **creates a potentially billable drive**. It is not the
[resumable chunk protocol](upload.md). Obtain credentials securely and select a
trusted location yourself; do not derive it from a redirect or untrusted input.

```python
from cloudsigma.drive_upload import DriveUpload

client = DriveUpload(location="zrh", username=username, password=password)
with open("disk.raw", "rb") as image:
    drive_uuid = client.upload(image, timeout=1800)
```

The [declaration and curl example](https://docs.cloudsigma.com/en/latest/upload_download.html#uploading-a-drive-image)
use `POST https://direct.{loc}.cloudsigma.com/api/2.0/drives/upload/`.
The prose uses singular `/drive/upload/` and says a filename is ignored. Only
that **plural**, filename-free request is sent. No alternate route, redirects,
retries, ambient credentials, proxies or shared SDK session. TLS verification
is mandatory. Basic credentials are Latin-1; location is a single lower-case
alphanumeric label with optional internal hyphens, not a URL.

Pass a stable, seekable, nonempty binary file. Its **remaining bytes** determine
`Content-Length` and thus the requested drive size; seek to zero for the whole
image. Minimum drive size can cause provider-side enlargement. The SDK streams
raw `application/octet-stream` bytes in at most 64 KiB reads, without multipart
or chunk framing. The caller owns the file; failure can leave it partway through.

`timeout` is a positive number of seconds up to 3600, used for socket operations
and cooperative elapsed-time checks. Blocking DNS, I/O or cleanup may overrun it.
Local option/measurement errors raise `ValueError`. As SDK policy accept only a
2xx response with a plain hyphenated UUID (optional surrounding whitespace,
at most 128 bytes, identity encoding); return lower-case text. The docs do not
specify an exact status or response media type. `DriveUploadStatusError.status`
exposes a refused HTTP status. For any `DriveUploadError`, including timeout,
interruption or an unexpected response, **check your drives before retrying**:
the server may already have created one. No rollback or resume is attempted.
