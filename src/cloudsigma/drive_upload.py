"""One-shot raw drive creation, separate from resumable uploads."""
import re
import time

import requests


class DriveUploadError(Exception):
    """The upload failed or its outcome is uncertain; do not blindly retry."""


class DriveUploadStatusError(DriveUploadError):
    def __init__(self, status):
        self.status = status
        super().__init__('drive upload status %d' % status)


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise DriveUploadError('upload timeout')
    return seconds


class _Body:
    """Expose only a fixed-size, non-rewindable window to Requests."""
    def __init__(self, source, size, deadline):
        self.source = source
        self.remaining = size
        self.deadline = deadline

    def __len__(self):
        return self.remaining

    def read(self, size=-1):
        _remaining(self.deadline)
        if not self.remaining or size == 0:
            return b''
        limit = min(self.remaining, 65536)
        if size is not None and size > 0:
            limit = min(limit, size)
        data = self.source.read(limit)
        _remaining(self.deadline)
        if not isinstance(data, bytes) or not 0 < len(data) <= limit:
            raise DriveUploadError('invalid or truncated image')
        self.remaining -= len(data)
        return data


def _probe_size(source):
    try:
        if source.read(0) != b'':
            raise ValueError
        start = source.tell()
        try:
            source.seek(0, 2)
            end = source.tell()
        finally:
            source.seek(start)
        if (type(start) is int and type(end) is int and 0 <= start < end
                and source.tell() == start):
            return end - start
    except Exception:
        # Arbitrary file objects may disclose paths in their exceptions.
        return None
    return None


class DriveUpload:
    """Basic authentication only, at an explicit CloudSigma direct location."""
    def __init__(self, *, location, username, password):
        if (not isinstance(location, str) or len(location) > 63
                or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', location)):
            raise ValueError('invalid location')
        for value in (username, password):
            if (not isinstance(value, str) or not value
                    or any(ord(c) < 32 or ord(c) == 127 or ord(c) > 255 for c in value)):
                raise ValueError('invalid Basic credentials')
        if ':' in username:
            raise ValueError('invalid Basic credentials')
        self._url = 'https://direct.' + location + '.cloudsigma.com/api/2.0/drives/upload/'
        self._auth = (username, password)

    def upload(self, source, *, timeout):
        """POST from current position through measured EOF; return UUID text.

        Source stays open. Timeout in seconds is cooperative, not a hard deadline.
        A failure after dispatch does not mean the drive was not created.
        """
        if type(timeout) not in (int, float) or not 0 < timeout <= 3600:
            raise ValueError('invalid upload timeout')
        deadline = time.monotonic() + timeout
        size = _probe_size(source)
        if size is None:
            raise ValueError('expected a nonempty seekable binary image')
        body = _Body(source, size, deadline)
        headers = {'Content-Type': 'application/octet-stream', 'Accept-Encoding': 'identity',
                   'Content-Length': str(size)}
        try:
            request = requests.Request('POST', self._url, auth=self._auth,
                                       headers=headers, data=body).prepare()
            if (request.url != self._url or request.headers.get('Content-Length') != str(size)
                    or 'Transfer-Encoding' in request.headers):
                raise DriveUploadError('unexpected prepared request')
            # Direct adapter dispatch: no Session redirect preparation/following,
            # ambient proxy/netrc/cookie handling, or shared retry configuration.
            adapter = requests.adapters.HTTPAdapter(max_retries=0)
            try:
                with adapter.send(request, stream=True, verify=True, proxies={},
                                  timeout=_remaining(deadline)) as response:
                    _remaining(deadline)
                    if response.url != self._url:
                        raise DriveUploadError('unexpected response URL')
                    if not 200 <= response.status_code < 300:
                        raise DriveUploadStatusError(response.status_code)
                    if body.remaining:
                        raise DriveUploadError('incomplete upload')
                    if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                        raise DriveUploadError('unexpected response encoding')
                    result = response.raw.read(129, decode_content=False)
                    _remaining(deadline)
                    if len(result) > 128 or not re.fullmatch(
                            rb'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', result.strip()):
                        raise DriveUploadError('invalid drive UUID response')
                    return result.strip().decode('ascii').lower()
            finally:
                adapter.close()
        except DriveUploadError:
            raise
        except Exception:
            # Transport and file exceptions can include credentials or local paths.
            pass
        raise DriveUploadError('drive upload failed')
