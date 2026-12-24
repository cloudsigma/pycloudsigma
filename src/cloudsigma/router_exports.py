"""One-page traffic exports and private OpenVPN attachments, never JSON GET retries."""
import csv
from dataclasses import dataclass, field
import io
import json
import re

import requests

from .errors import ApiClientError


@dataclass(frozen=True)
class TrafficExport:
    """One validated page; the sensitive body is omitted from repr."""
    data: bytes = field(repr=False)
    next_cursor: int
    has_more: bool
    cursor_gap: bool
    source_gaps: int


def event_query(after, limit, source, application, action, format):
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('invalid traffic event cursor or limit')
    if source not in (None, 'appid', 'domain', 'connection', 'tls'):
        raise ValueError('invalid traffic event source')
    if action not in (None, 'blocked', 'allowed', 'observed', 'unknown'):
        raise ValueError('invalid traffic event action')
    if application is not None and (not isinstance(application, str) or not application):
        raise ValueError('invalid application')
    params = {'after': after, 'limit': limit, 'format': format, 'source': source,
              'application': application, 'action': action}
    return {k: v for k, v in params.items() if v is not None}


def _status(response, **kwargs):
    # Requests otherwise consumes a redirect body to prepare Response.next,
    # even with allow_redirects=False. Do not retain or render error bodies.
    if response.status_code != 200:
        response.close()
        raise ApiClientError('router download refused', response.status_code)


def _digest(auth):
    def discard_challenge(response, **kwargs):
        # HTTPDigestAuth reads .content before its challenge resend. Discard
        # that body first; the auth handler needs only the header and cookies.
        if 400 <= response.status_code < 500:
            response.close()
            response._content = b''

    def prepare(request):
        request.register_hook('response', discard_challenge)
        return auth(request)
    return prepare


def _number(value):
    if not re.fullmatch(r'[0-9]{1,20}', value):
        raise ApiClientError('invalid router download header')
    return int(value)


def _flag(value):
    if value.lower() in ('true', '1'):
        return True
    if value.lower() in ('false', '0'):
        return False
    raise ApiClientError('invalid router download flag')


def _read(response, allowed, max_bytes):
    headers = response.headers
    mime = headers.get('Content-Type', '').partition(';')[0].strip().lower()
    if (mime not in allowed or headers.get('Content-Encoding', 'identity').lower() != 'identity'
            or 'Content-Range' in headers):
        raise ApiClientError('unexpected router download representation')
    length = headers.get('Content-Length')
    if length is not None:
        length = _number(length)
        if length > max_bytes or 'Transfer-Encoding' in headers:
            raise ApiClientError('invalid router download size or framing')
    data = bytearray()
    for chunk in response.iter_content(chunk_size=min(32768, max_bytes + 1)):
        if len(data) + len(chunk) > max_bytes:
            raise ApiClientError('router download size limit exceeded')
        data.extend(chunk)
    if length is not None and len(data) != length:
        raise ApiClientError('incomplete router download')
    return bytes(data)


def _validate(data, format):
    # Reject JSON/HTML errors masquerading as attachments. Never include
    # parser input (which may contain private key material) in diagnostics.
    text = data.decode('utf-8-sig')
    if '\x00' in text:
        raise ValueError
    if format == 'profile':
        if not re.search(r'(?m)^\s*(?:client|tls-client)(?:\s|$)', text):
            raise ValueError
    elif format == 'csv':
        if text.lstrip().startswith(('{', '[', '<')):
            raise ValueError
        rows = csv.reader(io.StringIO(text, newline=''), strict=True)
        header = next(rows, [])
        if len(header) < 2 or any(len(row) != len(header) for row in rows):
            raise ValueError
    else:
        for line in io.StringIO(text):
            record = json.loads(line)
            if not isinstance(record, dict) or not record or 'error' in record or 'errors' in record:
                raise ValueError


def download(client, path, format, max_bytes, otp, params=None):
    """Bound the whole page, validate it and only then return it to the caller."""
    allowed = {'profile': ('application/x-openvpn-profile',), 'csv': ('text/csv',),
               'ndjson': ('application/x-ndjson', 'application/ndjson')}[format]
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError('max_bytes must be a positive integer')
    url = client._get_full_url(path)
    if not url.lower().startswith('https://') or client.login_method == client.LOGIN_METHOD_NONE:
        raise ValueError('router downloads require authenticated HTTPS')
    kwargs = client._get_req_args(query_params=params, otp=otp)
    kwargs['headers'].update({'Accept': ', '.join(allowed), 'Accept-Encoding': 'identity'})
    kwargs['hooks'] = {'response': _status}
    if isinstance(kwargs.get('auth'), requests.auth.HTTPDigestAuth):
        kwargs['auth'] = _digest(kwargs['auth'])
    try:
        with client.http.get(url, stream=True, **kwargs) as response:
            if response.status_code != 200:
                raise ApiClientError('router download refused', response.status_code)
            data = _read(response, allowed, max_bytes)
            _validate(data, format)
            if format == 'profile':
                return data
            headers = response.headers
            cursor = _number(headers.get('X-Next-Cursor', ''))
            more = _flag(headers.get('X-Has-More', ''))
            if cursor < params['after'] or (more and (cursor == params['after'] or not data)):
                raise ApiClientError('traffic export cursor did not advance')
            return TrafficExport(data, cursor, more, _flag(headers.get('X-Cursor-Gap', '')),
                                 _number(headers.get('X-Source-Gaps', '')))
    except (OSError, ValueError, csv.Error, RecursionError, requests.RequestException):
        raise ApiClientError('invalid or interrupted router download') from None
