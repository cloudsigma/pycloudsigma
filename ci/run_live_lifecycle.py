"""Bounded QA lifecycles using the installed SDK and exclusively owned objects.

This runner deliberately does not discover the legacy acceptance suite. In
particular its tag setup removes account-wide resources. Only the fresh IDs
acknowledged by this process are eligible for mutation or cleanup here.
"""
import hashlib
import http.client
import json
import logging
import math
import os
import re
import signal
import sys
import time
import uuid
import requests
import urllib3

ENDPOINT = 'https://next.cloudsigma.com/api/2.0/'
DRIVE_SIZE = 1024 ** 3
MAX_BYTES = 1024 ** 2
POLL_ATTEMPTS = 8
POLL_INTERVAL = 2
_UNSET = object()
_ABSENT = object()
AMBIGUOUS_CREATE = 'create outcome or ownership is not established'


class AcceptanceError(Exception):
    """A bounded acceptance assertion failed."""


class OwnershipError(AcceptanceError):
    """An object cannot be safely identified as this invocation's object."""


class AcceptanceInterrupted(AcceptanceError):
    """A termination signal requested cleanup of the active lifecycle."""


def _safe_error(exc):
    result = {'error_type': type(exc).__name__}
    status = getattr(exc, 'status_code', None)
    if type(status) is int:
        result['status_code'] = status
    return result


def _valid_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def _require(condition):
    if not condition:
        raise OwnershipError('ambiguous lifecycle evidence')


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _finite(token):
    number = float(token)
    _require(math.isfinite(number))
    return number


def _absence(value):
    # A detail 404 can be empty, or carry one provider error (errors.json).
    # Do not treat arbitrary structured data or a mixed error list as absence.
    if value == {}:
        return
    if isinstance(value, dict) and set(value) in ({'errors'}, {'error'}):
        if isinstance(value.get('error'), str):
            _require(value['error'].strip().lower() in ('not found', 'not found.'))
            return
        value = next(iter(value.values()))
    if isinstance(value, list):
        _require(len(value) == 1)
        value = value[0]
    _require(isinstance(value, dict) and value.get('error_type') == 'notexist')
    _require(set(value) <= {'error_type', 'error_message', 'error_point'})
    _require(isinstance(value.get('error_message', ''), str))
    _require(value.get('error_point') is None or isinstance(value['error_point'], str))


def _no_errors(value):
    if isinstance(value, dict):
        _require(not {'error', 'errors', 'error_type', 'error_point', 'error_message',
                      'exception', 'objects'}.intersection(value))
        _require(value.get('success', True) is True and value.get('supported', True) is True
                 and value.get('unsupported', False) is False)
        status = value.get('status', '')
        _require(isinstance(status, str) and status.strip().lower() not in
                 ('error', 'failed', 'failure', 'unsupported'))
        for child in value.values():
            _no_errors(child)
    elif isinstance(value, list):
        for child in value:
            _no_errors(child)


def _error_body(value):
    # A failed update can still be followed by a cleanup read. A purported
    # error carrying resource evidence must not be forgotten on that path.
    if isinstance(value, dict):
        _require(not {'objects', 'owner', 'owner_uuid', 'resource_uri', 'uuid', 'name',
                      'mounted_on', 'resources', 'snapshots', 'grantees'}.intersection(value))
        _require(value.get('success', False) is False)
        for child in value.values():
            _error_body(child)
    elif isinstance(value, list):
        for child in value:
            _error_body(child)


def _tag_chunks(raw):
    # The pinned http.client and urllib3 decoders can discard a bad delimiter
    # or accept EOF in the trailer section. Inspect the still-unread HTTP/1.1
    # stream, not already dechunked bytes. Never reuse this connection.
    from http.client import HTTPResponse
    message = raw._original_response
    _require(isinstance(message, HTTPResponse) and message is raw._fp
             and raw.version == message.version == 11 and message.chunked
             and raw.length_remaining is message.length is None
             and raw.chunk_left is message.chunk_left is None)
    stream = message.fp
    data = bytearray()
    try:
        # Bound framing overhead as well as payload. No extensions or trailers.
        count = 0
        while True:
            line = stream.readline(19)
            _require(re.fullmatch(rb'[0-9A-Fa-f]{1,16}\r\n', line))
            size = int(line[:-2], 16)
            if size == 0:
                _require(data and stream.read(2) == b'\r\n')
                return bytes(data)
            count += 1
            _require(count <= 4096 and len(data) + size <= MAX_BYTES)
            chunk = stream.read(size)
            _require(len(chunk) == size and stream.read(2) == b'\r\n')
            data.extend(chunk)
    finally:
        raw.close()
        raw.release_conn()


class _TagHTTPResponse(http.client.HTTPResponse):
    """Enforce complete CRLF header lines before stdlib normalization."""
    def begin(self):
        if self.headers is not None:
            return super().begin()
        class Checked:
            def __init__(self, stream):
                self.stream, self.total, self.status, self.done = stream, 0, True, False

            def readline(self, limit=-1):
                line = self.stream.readline(limit)
                self.total += len(line)
                _require(line.endswith(b'\r\n') and self.total <= 65536)
                if self.status:
                    _require(line.startswith(b'HTTP/'))
                    self.status, self.done = False, False
                elif line == b'\r\n':
                    self.status, self.done = True, True
                else:
                    # Without a separator a chunk-size line can be mistaken for
                    # a header by the stdlib. Never accept folding or bare CR/LF.
                    name, colon, value = line[:-2].partition(b':')
                    _require(colon and re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
                             and b'\r' not in value and b'\n' not in value)
                return line

        source = self.fp
        self.fp = checked = Checked(source)
        try:
            result = super().begin()
            _require(checked.done)
            return result
        finally:
            # HTTPResponse.close flushes fp even when begin raises. Preserve the
            # actual transport error and close the original stream normally.
            self.fp = source


class _TagHTTPConnection(urllib3.connection.HTTPSConnection):
    """Tag-only urllib3 connection using the strict response parser."""
    response_class = _TagHTTPResponse


class _TagHTTPAdapter(requests.adapters.HTTPAdapter):
    """Use the strict connection only in an invocation-local tag session."""
    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        class Pool(urllib3.HTTPSConnectionPool):
            ConnectionCls = _TagHTTPConnection
        manager = urllib3.PoolManager(num_pools=connections, maxsize=maxsize, block=block, **pool_kwargs)
        manager.pool_classes_by_scheme = dict(manager.pool_classes_by_scheme, https=Pool)
        self.poolmanager = manager


def _bounded_body(response, *, tag=False):
    headers = response.headers
    _require(headers.get('Content-Encoding', 'identity').lower() == 'identity')
    length = headers.get('Content-Length')
    transfer = headers.get('Transfer-Encoding')
    if transfer is not None:
        _require(transfer.lower() == 'chunked' and response.status_code != 204)
    if length is not None:
        _require(transfer is None and length.isascii() and length.isdigit()
                 and int(length) <= MAX_BYTES)
    # The response hook runs before Session.send can consume even redirect
    # bodies. Replay only the bounded bytes to the installed SDK decoder.
    data = response._content
    if tag and transfer is not None:
        # This must also hold if a prior response disabled optional contrast.
        _strict_headers(response)
        data = _tag_chunks(response.raw)
    elif data is False:
        data = response.raw.read(MAX_BYTES + 1)
    _require(isinstance(data, bytes) and len(data) <= MAX_BYTES
             and (length is None or int(length) == len(data)))
    response._content, response._content_consumed = data, True
    response.encoding = 'utf-8'
    return data


class _TagConflict(OwnershipError):
    """Positive contradictory identity or isolation evidence, not a missed read."""


def _strict_headers(response):
    # Requests merges repeated headers. Check the adapter's unmerged view too.
    headers = response.headers
    adapter = response.raw
    raw = adapter.headers
    _require(type(response.status_code) is int and adapter.status == response.status_code
             and adapter.tell() == 0 and adapter.chunked == ('Transfer-Encoding' in headers)
             and not response.history and not response.cookies
             and {k.lower() for k in raw} == {k.lower() for k in headers})
    message = adapter._original_response
    if message is not None:
        _require(message is adapter._fp and message.status == adapter.status
                 and not message.msg.defects and not message.msg.get_payload()
                 and {k.lower() for k in message.msg} == {k.lower() for k in raw}
                 and all(message.msg.get_all(k) == raw.getlist(k) for k in raw))
    for key, value in headers.items():
        fields = raw.getlist(key)
        if key.lower() == 'vary':
            # RFC 9110 field-name list, preserving exact Requests combination.
            _require(fields and ', '.join(fields) == value)
            for field in fields:
                for name in field.split(','):
                    token = name.strip(' \t')
                    _require(token != '*' and re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", token))
        else:
            _require(fields == [value])
    if response.request.method != 'POST':  # _wire checks a supplied creation link.
        _require('Location' not in headers and 'Content-Location' not in headers)
    _require(not any(k in headers for k in (
        'Content-Range', 'Retry-After', 'Refresh',
        'Set-Cookie', 'WWW-Authenticate', 'Proxy-Authenticate', 'Trailer',
        'Link', 'Warning', 'X-Next-Page', 'X-Total-Count')))
    for key in ('RateLimit-Remaining', 'X-RateLimit-Remaining'):
        if key in headers:
            _require(re.fullmatch('[1-9][0-9]*', headers[key]))
    _require(headers.get('Age', '0') == '0' and response._content is False
             and not response._content_consumed)
    if 'Transfer-Encoding' in headers:
        _require(headers['Transfer-Encoding'].lower() == 'chunked' and 'Content-Length' not in headers
                 and (response.request.method, response.status_code) in
                 (('GET', 200), ('PUT', 200), ('POST', 201)))
    elif response.status_code in (200, 201):
        _require('Content-Length' in headers)
    elif response.status_code == 204:
        _require(headers.get('Content-Length', '0') == '0')
    if 'Content-Length' in headers:
        _require(re.fullmatch(r'0|[1-9][0-9]*', headers['Content-Length']))
    for key in ('X-API-Version', 'X-Request-ID'):
        value = headers.get(key, '')
        _require(value and value.isascii() and value.isprintable() and not {' ', ','}.intersection(value))


def _complete(value):
    # Profile payloads and user metadata are not fixed schemas. Reject partial
    # or error signals at any depth before using even the identity projection.
    if isinstance(value, dict):
        _require(not {'partial', 'truncated', 'incomplete', 'failure', 'failed', 'has_more',
                      'error_code', 'error_description'}.intersection(value))
        for item in value.values():
            _complete(item)
    elif isinstance(value, list):
        for item in value:
            _complete(item)


def _tag_rows(doc, owner, identity, renamed):
    _require(type(doc) is dict and type(doc.get('objects')) is list)
    rows = doc['objects']
    # Even an incomplete page can contradict ownership. Do not let a bad
    # count or a different malformed row erase positive conflict evidence.
    for row in rows:
        if type(row) is dict and row.get('uuid') == identity:
            try:
                _owned(row, identity, {renamed}, 'tags',
                       owner=owner if 'owner' in row else _UNSET, partial=True)
            except OwnershipError:
                raise _TagConflict() from None
    _require(set(doc) == {'meta', 'objects'})
    meta = doc['meta']
    _require(type(meta) is dict
             and set(meta) <= {'limit', 'offset', 'total_count', 'next', 'previous'}
             and all(type(meta.get(k)) is int for k in ('limit', 'offset', 'total_count'))
             and meta['offset'] == 0 and meta['limit'] == 100
             and meta['total_count'] == len(rows) <= meta['limit']
             and meta.get('next') is None and meta.get('previous') is None)
    by_id = {}
    names = set()
    short = {'uuid', 'name', 'resource_uri'}
    for row in rows:
        _require(type(row) is dict)
        key, name = row.get('uuid'), row.get('name')
        _require(set(row) in (short, short | {'meta', 'resources', 'owner'})
                 and _valid_uuid(key) and uuid.UUID(key).int and key not in by_id
                 and isinstance(name, str) and name.strip() and name not in names)
        _reference(row, 'tags', key)
        if 'owner' in row:
            _require(_owner(row) == owner and type(row['meta']) is dict
                     and type(row['resources']) is list)
            _no_errors(row)
            _complete(row)
            for ref in row['resources']:
                _require(type(ref) is dict and set(ref) == {'owner', 'res_type', 'uuid', 'resource_uri'}
                         and _owner(ref) == owner and _valid_uuid(ref['uuid'])
                         and ref['res_type'] in ('servers', 'drives', 'ips', 'vlans', 'snapshots'))
                _reference(ref, ref['res_type'], ref['uuid'])
        names.add(name)
        # Preserve exact field presence, values and JSON types, independent of key order.
        by_id[key] = json.dumps(row, sort_keys=True, allow_nan=False)
    return by_id, names


class _TagProof:
    """Invocation-local proof. No inventory value is ever used as a write target."""
    profile = ENDPOINT + 'profile/'
    summary = ENDPOINT + 'tags/?limit=100'

    def __init__(self, common):
        import requests
        self.common = common
        self.auth = common['username'], common['password']
        _require(':' not in self.auth[0] and all(value.isprintable() for value in self.auth))
        self.basic = requests.auth._basic_auth_str(*self.auth)
        self.ids = set()
        self.version = self.before = self.candidate = None
        self.eligible = True
        self.deleted = False

    def observe(self, response):
        _strict_headers(response)
        version = response.headers['X-API-Version']
        request_id = response.headers['X-Request-ID']
        _require(self.version in (None, version) and request_id not in self.ids)
        self.version = version
        self.ids.add(request_id)

    def session(self):
        """Arm exactly one dispatch per SDK operation or isolated summary read."""
        import requests
        proof = self

        class Fixed(requests.Session):
            expected = reply = expected_hook = None

            def send(self, request, **options):
                expected, self.expected = self.expected, None
                self.reply = None

                def check():
                    _require(expected == (request.method, request.url)
                             and request.headers.get('Authorization') == proof.basic
                             and request.headers.get('Accept-Encoding') == 'identity'
                             and request.headers.get('Cache-Control') == 'no-cache'
                             and not self.cookies and {k.lower() for k in request.headers} <= {
                                 'user-agent', 'accept-encoding', 'accept', 'connection', 'cache-control',
                                 'authorization', 'content-type', 'content-length'}
                             and (request.method not in ('GET', 'DELETE') or (
                                 request.body is None and request.headers.get('Content-Length', '0') == '0')))

                check()
                _require(not self.trust_env and options.get('verify') is True
                         and options.get('stream') is True and not options.get('cert')
                         and not options.get('proxies') and options.get('timeout') == (5, 10)
                         and options.get('allow_redirects') is False
                         and self.get_adapter(request.url).max_retries.total == 0)
                _require(request.hooks['response'] == [self.expected_hook])
                hook = self.expected_hook

                def bound(response, **kwargs):
                    try:
                        check()
                        _require(self.reply is None and response.request is request
                                 and response.url == expected[1] and not response.history)
                        self.reply = response
                        hook(response, **kwargs)
                    except Exception:
                        response.close()
                        raise

                request.hooks['response'] = [bound]
                return super().send(request, **options)

        session = Fixed()
        session.trust_env = False
        session.stream = True
        session.headers.update({'Accept-Encoding': 'identity', 'Cache-Control': 'no-cache'})
        session.mount('https://', _TagHTTPAdapter(max_retries=0))
        return session

    def read(self, url, sdk):
        from cloudsigma import resource
        _require(url in (self.profile, self.summary))
        with self.session() as session:
            session.expected = ('GET', url)

            def inspect(response, **kwargs):
                self.observe(response)
                _require(response.status_code == 200
                         and re.fullmatch(r'application/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*'
                                          r'(?:utf-8|"utf-8"))?', response.headers.get('Content-Type', ''),
                                          re.IGNORECASE | re.ASCII))
                data = _bounded_body(response, tag=True)
                session.doc = json.loads(data.decode('utf-8'), object_pairs_hook=_unique,
                                         parse_float=_finite, parse_constant=_finite)

            session.expected_hook = inspect
            if sdk:
                factory = resource.Profile if url == self.profile else resource.Tags
                client = factory(session=session, **self.common)
                client.attach_response_hook(inspect)
                value = client.get() if url == self.profile else client.list_raw(query_params={'limit': 100})
                _require(client.c.resp is session.reply and json.dumps(value, sort_keys=True)
                         == json.dumps(session.doc, sort_keys=True))
            else:
                reply = session.get(url, auth=self.auth, allow_redirects=False, timeout=(5, 10),
                                    hooks={'response': inspect})
                _require(reply is session.reply)
            return session.doc

    def inventory(self):
        views = []
        for sdk in (False, True):
            profile = self.read(self.profile, sdk)
            _require(type(profile) is dict)
            if (('email' in profile and profile['email'] != self.auth[0])
                    or ('uuid' in profile and profile['uuid'] != self.owner)
                    or ('owner' in profile and _owner(profile) != self.owner)):
                raise _TagConflict()
            _require({'email', 'uuid'} <= set(profile) and 'owner_uuid' not in profile)
            _no_errors(profile)
            _complete(profile)
            if 'resource_uri' in profile:
                _require(profile['resource_uri'] == '/api/2.0/profile/')
            views.append(_tag_rows(self.read(self.summary, sdk), self.owner, self.identity, self.renamed))
        _require(views[0] == views[1])
        return views[0]

    def prepare(self, identity, owner, original):
        if not self.eligible or not _valid_uuid(owner) or not uuid.UUID(owner).int or not uuid.UUID(identity).int:
            return
        self.identity, self.owner = identity, owner
        self.original, self.renamed = original, original + '-updated'
        try:
            rows, names = self.inventory()
            _require(identity in rows and self.renamed in names and original not in names)
            del rows[identity]
            self.before = rows
        except _TagConflict:
            raise OwnershipError('contradictory pre-delete evidence') from None
        except AcceptanceInterrupted:
            raise
        except Exception:
            # Unavailable, partial or disagreeing lists cannot grant fallback
            # credit. Do not strand an otherwise independently owned object.
            self.before = None

    def confirm(self):
        try:
            rows, names = self.inventory()
            _require(self.before == rows and self.identity not in rows
                     and not {self.original, self.renamed}.intersection(names))
        except AcceptanceInterrupted:
            raise
        except Exception:
            raise OwnershipError('inconclusive post-delete inventory') from None


class _BoundTags:
    """Bind SDK return values/errors to the exact requests observed by this run."""
    def __init__(self, client, proof, session):
        self.client, self.proof, self.session = client, proof, session
        self.c = client.c
        self.detail = None

    def call(self, method, url, operation, *args):
        self.session.expected = (method, url)
        self.session.reply = None
        value = operation(*args)
        _require(self.session.expected is None)
        reply = self.session.reply
        if reply is None:
            # No hook evidence: the legacy resource contract alone is never
            # eligible for corroboration, even with a status-bearing error.
            self.proof.eligible = False
            _require(self.proof.before is None)
        else:
            _require(self.c.resp is reply)
            if self.proof.eligible and method != 'DELETE':
                wire = json.loads(reply.content.decode('utf-8'))
                if 'objects' in wire:
                    wire, = wire['objects']
                _require(json.dumps(wire, sort_keys=True) == json.dumps(value, sort_keys=True))
                _complete(wire)
                # Do not assume unknown relationship fields mean isolation.
                _require(set(wire) <= {'uuid', 'name', 'owner', 'resources', 'meta', 'resource_uri'}
                         and type(wire.get('meta', {})) is dict)
        return value

    def create(self, definition):
        result = self.call('POST', ENDPOINT + 'tags/', self.client.create, definition)
        if isinstance(result, dict) and _valid_uuid(result.get('uuid')):
            self.detail = ENDPOINT + 'tags/' + result['uuid'] + '/'
        return result

    def update(self, identity, definition):
        return self.call('PUT', self.detail, self.client.update, identity, definition)

    def delete(self, identity):
        value = self.call('DELETE', self.detail, self.client.delete, identity)
        if self.proof.before is not None:
            _require(value is None and self.session.reply.status_code == 204
                     and self.session.reply.content == b'')
            self.proof.deleted = True
        return value

    def get(self, identity):
        from cloudsigma.errors import ClientError
        self.proof.candidate = None
        try:
            value = self.call('GET', self.detail, self.client.get, identity)
            _require(self.proof.candidate is None)
            return value
        except ClientError as exc:
            reply = self.session.reply
            if self.proof.before is not None:
                _require(reply is not None and reply is self.c.resp and type(exc.status_code) is int
                         and exc.status_code == reply.status_code
                         and exc.request_id == reply.headers.get('X-Request-ID'))
            if self.proof.candidate is not None:
                _require(type(exc) is ClientError and exc.message == '' and self.proof.candidate is reply)
            elif exc.status_code == 404 and self.c.resp is not None:
                _require(not self.c.resp.headers.get('Content-Type', '').lower().startswith('text/html'))
            raise


class _CleanupEvidence:
    """Last cleanup call only. Never infer a response from an SDK exception."""
    responses = {'pre_read': 'pre_response', 'delete_invoked': 'delete_response',
                 'absence_read': 'absence_response'}
    reasons = ('no_response', 'framing', 'headers', 'status', 'body', 'mime',
               'absence_shape', 'sdk', 'ownership_or_isolation', 'already_absent',
               'not_converged', 'inventory')

    def __init__(self, tags=None):
        self.tags = tags
        self.phase = self.reason = self.status = self.delete_status = None

    def start(self, phase):
        self.phase, self.reason, self.status = phase, 'no_response', None

    def hook(self, response, **kwargs):
        if self.tags is not None and self.tags.eligible:
            try:
                self.tags.observe(response)
            except (OwnershipError, AttributeError):
                self.tags.eligible = False
        if self.phase is None:
            return _wire(response, tag=self.tags is not None, **kwargs)
        self.phase = self.responses.get(self.phase, self.phase)
        self.status = response.status_code
        _wire(response, evidence=self, tag=self.tags is not None, **kwargs)
        self.reason = 'sdk'
        if self.phase == 'delete_response':
            self.delete_status = self.status
        return None

    def public(self):
        if (type(self.phase) is not str or self.phase not in (*self.responses, *self.responses.values())
                or type(self.reason) is not str or self.reason not in self.reasons):
            return None
        result = {'phase': self.phase, 'reason': self.reason}
        if (self.phase in self.responses.values() and type(self.status) is int
                and 100 <= self.status <= 599):
            result['status_code'] = self.status
        if (self.phase in ('absence_read', 'absence_response')
                and type(self.delete_status) is int and self.delete_status == 204):
            result['delete_status'] = self.delete_status
        return result


def _wire(response, *, evidence=None, tag=False, **kwargs):
    reason = 'framing'
    try:
        data = _bounded_body(response, tag=tag)
        reason = 'headers'
        method, status = response.request.method, response.status_code
        absent = status == 404 and method == 'GET'
        headers = response.headers
        _require('Retry-After' not in headers and headers.get('X-RateLimit-Remaining') != '0')
        failed = 400 <= status < 600 and not absent
        if failed and not data:
            return  # Let the SDK raise its typed HTTP failure.
        if not failed:
            if not absent:
                reason = 'status'
                _require(status == {'POST': 201, 'GET': 200, 'PUT': 200, 'DELETE': 204}[method])
            reason = 'headers'
            _require(not any(key in headers for key in (
                'Content-Range', 'WWW-Authenticate', 'Proxy-Authenticate')))
        if absent or status == 204:
            _require('Location' not in headers and 'Content-Location' not in headers)
            if not data and (status == 204 or 'Content-Type' not in headers):
                return
            reason = 'body'
            _require(absent)
        reason = 'mime'
        tags = evidence.tags if evidence is not None else None
        if (absent and not data and tags is not None and tags.eligible and tags.deleted
                and evidence.phase == 'absence_response' and evidence.delete_status == 204
                and headers.get('Content-Length') == '0'
                and re.fullmatch(r'text/html[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:utf-8|"utf-8")',
                                 headers.get('Content-Type', ''), re.IGNORECASE | re.ASCII)):
            tags.candidate = response  # Not credit: require SDK error and independent contrast.
            return
        mime, *params = headers.get('Content-Type', '').lower().split(';')
        _require(mime.strip() == 'application/json' and len(params) <= 1)
        if params:
            key, _, charset = params[0].partition('=')
            _require(key.strip() == 'charset' and charset.strip() in ('utf-8', '"utf-8"'))
        if absent and not data:
            return
        reason = 'body'
        value = json.loads(data.decode('utf-8'), object_pairs_hook=_unique,
                           parse_float=_finite, parse_constant=_finite)
        if failed:
            _error_body(value)
            return
        if absent:
            reason = 'absence_shape'
            _absence(value)
            return
        if isinstance(value, dict) and 'objects' in value:
            _require(set(value) == {'objects'})
            rows = value['objects']
            _require(isinstance(rows, list) and len(rows) == 1)
            value = rows[0]
        _require(isinstance(value, dict) and value)
        _no_errors(value)
        reason = 'headers'
        for header in ('Location', 'Content-Location'):
            if header in headers:
                kind = response.request.url[len(ENDPOINT):].split('/')[0]
                path = f"{kind}/{value['uuid']}/"
                _require(headers[header] in (ENDPOINT + path, '/api/2.0/' + path))
    except Exception:
        if evidence is not None:
            evidence.reason = reason
        # In particular, never let malformed 404 evidence escape as an SDK
        # ClientError with status_code=404, or a later clean read erase it.
        try:
            response.close()
        finally:
            raise OwnershipError('untrustworthy lifecycle response') from None


def _reference(value, kind, identity):
    if 'resource_uri' in value:
        _require(value['resource_uri'] == f'/api/2.0/{kind}/{identity}/')


def _owner(value):
    if 'owner' not in value:
        return None
    owner = value['owner']
    _require(isinstance(owner, dict) and set(owner) <= {'uuid', 'resource_uri'}
             and _valid_uuid(owner.get('uuid')))
    _reference(owner, 'user', owner['uuid'])
    return owner['uuid']


def _owned(value, identity, names, scenario, *, owner=_UNSET, partial=False, deleting=False):
    _require(isinstance(value, dict) and value.get('uuid') == identity
             and isinstance(value.get('name'), str) and value['name'] in names)
    observed = _owner(value)
    _require(owner is _UNSET or observed == owner)
    _require(not {'owner_uuid', 'parent', 'parent_uuid', 'drive', 'drive_uuid',
                  'drives', 'nics'}.intersection(value))
    _reference(value, 'drives' if scenario == 'drive' else 'tags', identity)
    for key in ('resources', 'mounted_on', 'grantees', 'tags', 'snapshots', 'remote_snapshots'):
        if key in value:
            _require(value[key] == [])
    _require(value.get('backup_scheduler') is None)
    if not partial:
        _require(('mounted_on' if scenario == 'drive' else 'resources') in value)
    if scenario == 'drive':
        if not partial or 'size' in value:
            _require(type(value.get('size')) is int and value['size'] == DRIVE_SIZE)
        if not partial or 'media' in value:
            _require(value.get('media') == 'disk')
        if not partial or 'status' in value:
            allowed = ('deleting', 'unmounted') if deleting else ('creating', 'unmounted')
            _require(value.get('status') in allowed)
    return value


def _detail(resource, identity):
    # The offline resource contract raises a status-bearing exception. For a
    # real SDK client also require a fresh response and its typed HTTP error,
    # not a transport exception or a 404 left over from an earlier poll.
    client = getattr(resource, 'c', None)
    previous = getattr(client, 'resp', None)
    try:
        return resource.get(identity)
    except Exception as exc:
        if getattr(exc, 'status_code', None) != 404:
            raise
        if client is not None:
            from cloudsigma.errors import ClientError
            _require(isinstance(exc, ClientError) and client.resp is not previous
                     and client.resp is not None and client.resp.status_code == 404)
        return _ABSENT


def _read_until(resource, identity, names, scenario, expected_name,
                attempts, sleep, *, owner=_UNSET, evidence=None):
    for attempt in range(attempts):
        if evidence is not None:
            evidence.start('pre_read')
        value = _detail(resource, identity)
        if value is not _ABSENT:
            if evidence is not None:
                evidence.reason = 'ownership_or_isolation'
            _owned(value, identity, names, scenario, owner=owner)
            ready = scenario != 'drive' or value.get('status') == 'unmounted'
            if (expected_name is None or value['name'] == expected_name) and ready:
                return value
            if evidence is not None:
                evidence.reason = 'not_converged'
        elif expected_name is None:
            # Cleanup has not sent DELETE. Never turn this into deletion credit.
            return _ABSENT
        if attempt + 1 < attempts:
            sleep(POLL_INTERVAL)
    raise AcceptanceError('object did not converge within read budget')


def _cleanup(resource, identity, names, scenario, attempts, sleep, *, owner=_UNSET, evidence=None):
    if evidence is None:
        evidence = _CleanupEvidence()
    current = _read_until(resource, identity, names, scenario, None,
                          attempts, sleep, owner=owner, evidence=evidence)
    if current is _ABSENT:
        evidence.reason = 'already_absent'
        return {'status': 'absent'}
    # Never repeat DELETE, including after a transport failure with an unknown
    # provider outcome. Subsequent polling only checks absence.
    evidence.start('delete_invoked')
    resource.delete(identity)
    for attempt in range(attempts):
        evidence.start('absence_read')
        remaining = _detail(resource, identity)
        if remaining is _ABSENT:
            if evidence.tags is not None and evidence.tags.candidate is not None:
                evidence.reason = 'inventory'
                evidence.tags.confirm()
            return {'status': 'deleted', 'absence_confirmed': True}
        evidence.reason = 'ownership_or_isolation'
        _owned(remaining, identity, names, scenario, owner=owner, deleting=True)
        evidence.reason = 'not_converged'
        if attempt + 1 < attempts:
            sleep(POLL_INTERVAL)
    raise AcceptanceError('deletion did not converge within read budget')


def run_scenario(resource, scenario='tags', *, attempts=POLL_ATTEMPTS,
                 sleep=time.sleep, emit=None, owners=None, evidence=None):
    """Run one isolated CRUD cycle; failures and cleanup failures both survive.

    ``resource`` is a real SDK Tags/Drive instance in production and a strict
    in-memory resource in offline tests. A read-only summary can only
    corroborate absence; it cannot supply an identity for mutation.
    """
    if scenario not in ('tags', 'drive'):
        raise ValueError('unsupported scenario')
    if type(attempts) is not int or not 1 <= attempts <= POLL_ATTEMPTS:
        raise ValueError('invalid read attempt budget')
    name = 'pycloudsigma-qa-' + uuid.uuid4().hex
    updated_name = name + '-updated'
    result = {'scenario': scenario, 'run_name': name, 'status': 'failed',
              'checks': [], 'cleanup': {'status': 'not_created'}}
    identity = None
    names = {name}
    owner = None
    conflicted = False
    creation_started = False
    try:
        definition = {'name': name}
        if scenario == 'drive':
            definition.update({'media': 'disk', 'size': DRIVE_SIZE})
        if emit is not None:
            emit({'scenario': scenario, 'run_name': name,
                  'phase': 'create_attempt'})
        creation_started = True
        created = resource.create(definition)
        candidate = created.get('uuid') if isinstance(created, dict) else None
        if not _valid_uuid(candidate) or created.get('name') != name:
            raise OwnershipError('creation acknowledgement is ambiguous')
        # Preserve the acknowledged ID for private recovery, even if supplied
        # associations contradict custody. Only an isolated GET permits a write.
        identity = candidate
        result['resource_id'] = identity
        if emit is not None:
            emit({'scenario': scenario, 'run_name': name,
                  'resource_id': identity, 'phase': 'create_acknowledged'})
        owner = _owner(created)
        if owners is not None and owner is not None:
            # Same credentials across the invocation. This checks consistency,
            # not authorization or provenance of the configured account.
            owners.add(owner)
            _require(len(owners) == 1)
        _owned(created, identity, names, scenario, owner=owner, partial=True)
        result['checks'].append('create')
        _read_until(resource, identity, names, scenario, name, attempts, sleep, owner=owner)
        result['checks'].append('read_created')
        names.add(updated_name)
        update = {'name': updated_name}
        if scenario == 'tags':
            update['resources'] = []
        else:
            # The documented drive edit request carries the mutable drive
            # definition, rather than a name-only patch.  The next provider
            # rejects the latter with HTTP 400 even though the API prose says
            # that name is independently editable.
            update.update({'media': 'disk', 'size': DRIVE_SIZE})
        updated = resource.update(identity, update)
        _owned(updated, identity, {updated_name}, scenario, owner=owner)
        result['checks'].append('update')
        _read_until(resource, identity, names, scenario, updated_name,
                    attempts, sleep, owner=owner)
        names.discard(name)  # The rename has converged; do not accept regression.
        result['checks'].append('read_updated')
    except Exception as exc:
        conflicted = isinstance(exc, OwnershipError)
        result['failure'] = _safe_error(exc)
        if creation_started and identity is None:
            result['cleanup'] = {
                'status': 'manual_review_required',
                'reason': AMBIGUOUS_CREATE,
            }
    finally:
        if identity is not None:
            try:
                _require(not conflicted)
                if evidence is not None and evidence.tags is not None and 'failure' not in result:
                    try:
                        evidence.tags.prepare(identity, owner, name)
                    except AcceptanceInterrupted as exc:
                        # A signal during optional reads must not skip cleanup.
                        result['failure'] = _safe_error(exc)
                result['cleanup'] = _cleanup(
                    resource, identity, names, scenario, attempts, sleep, owner=owner,
                    evidence=evidence)
                cleanup = result['cleanup']
                # Already absent is idempotent cleanup, not CRUD evidence.
                if (cleanup.get('status') == 'deleted'
                        and cleanup.get('absence_confirmed') is True):
                    result['checks'].append('delete_and_confirm_absence')
                    if 'failure' not in result:
                        result['status'] = 'passed'
            except Exception as exc:
                result['status'] = 'failed'
                result['cleanup'] = {
                    'status': 'manual_review_required', **_safe_error(exc)}
    return result


def _public_error(value):
    # Neither exception strings nor arbitrary class names belong in CI logs.
    kind = value.get('error_type')
    known = ('AcceptanceError', 'AcceptanceInterrupted', 'OwnershipError',
             'ApiClientError', 'AuthError', 'ClientError', 'PermissionError',
             'ServerError', 'ConnectionError', 'Timeout', 'ConnectTimeout',
             'ReadTimeout', 'SSLError', 'ValueError', 'JSONDecodeError')
    result = {'error_type': kind if kind in known else 'Exception'}
    code = value.get('status_code')
    if type(code) is int and 100 <= code <= 599:
        result['status_code'] = code
    return result


def _emit_public(value, *, evidence=None):
    """Project both private recovery events and final results onto JSONL."""
    # These fields are generated locally, never copied from a provider object.
    receipt = {key: value[key] for key in ('scenario', 'run_name', 'phase',
                                          'status', 'checks') if key in value}
    if 'resource_id' in value:
        # Only run_scenario's validated, acknowledged canonical UUID reaches here.
        identity = value['resource_id'].encode('ascii')
        receipt['resource_sha256'] = hashlib.sha256(identity).hexdigest()
    if 'failure' in value:
        receipt['failure'] = _public_error(value['failure'])
    if 'cleanup' in value:
        cleanup = value['cleanup']
        public = {'status': cleanup['status']}
        if 'absence_confirmed' in cleanup:
            public['absence_confirmed'] = cleanup['absence_confirmed'] is True
        if 'error_type' in cleanup:
            public.update(_public_error(cleanup))
        if 'reason' in cleanup:
            public['reason'] = AMBIGUOUS_CREATE
        receipt['cleanup'] = public
        if (value.get('status') == 'failed' and evidence is not None
                and cleanup['status'] in ('manual_review_required', 'absent')):
            diagnostic = evidence.public()
            if diagnostic is not None:
                receipt['cleanup_evidence'] = diagnostic
    print(json.dumps(receipt, sort_keys=True), flush=True)


def _interrupted(signum, frame):
    raise AcceptanceInterrupted('termination requested')


def _run(environ):
    environ = os.environ if environ is None else environ
    if (environ.get('CLOUDSIGMA_QA_ALLOW_MUTATIONS') != 'true'
            or environ.get('CLOUDSIGMA_QA_ENDPOINT', ENDPOINT) != ENDPOINT
            or not environ.get('CLOUDSIGMA_QA_USERNAME')
            or not environ.get('CLOUDSIGMA_QA_PASSWORD')):
        print(json.dumps({'status': 'failed', 'error_type': 'ConfigurationError'}))
        return 2
    scenarios = environ.get('CLOUDSIGMA_QA_SCENARIOS', 'tags').split(',')
    if (not scenarios or len(scenarios) != len(set(scenarios))
            or any(item not in ('tags', 'drive') for item in scenarios)):
        print(json.dumps({'status': 'failed', 'error_type': 'ConfigurationError'}))
        return 2
    # Configuration is validated before importing any SDK config or networking.
    import requests
    from cloudsigma import resource
    common = dict(api_endpoint=ENDPOINT,
                  username=environ['CLOUDSIGMA_QA_USERNAME'],
                  password=environ['CLOUDSIGMA_QA_PASSWORD'],
                  login_method='basic', timeout=(5, 10), trust_env=False,
                  request_log_level='', retry_attempts=1)
    previous = signal.signal(signal.SIGTERM, _interrupted)
    results = []
    owners = set()
    try:
        for scenario in scenarios:
            factory = resource.Tags if scenario == 'tags' else resource.Drive
            tags = _TagProof(common) if scenario == 'tags' else None
            with (tags.session() if tags is not None else requests.Session()) as session:
                session.headers['Accept-Encoding'] = 'identity'
                session.stream = True
                client = factory(**common, session=session)
                evidence = _CleanupEvidence(tags)
                client.attach_response_hook(evidence.hook)
                if tags is not None:
                    session.expected_hook = evidence.hook
                    client = _BoundTags(client, tags, session)
                result = run_scenario(client, scenario, emit=_emit_public, owners=owners,
                                      evidence=evidence)
            results.append(result)
            _emit_public(result, evidence=evidence)
            if result['status'] != 'passed':
                break
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0 if all(item['status'] == 'passed' for item in results) else 1


def main(environ=None):
    # Transport warnings can include URLs and malformed response headers.
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        return _run(environ)
    except Exception:
        # Unexpected setup/transport errors must not escape as tracebacks.
        print(json.dumps({'status': 'failed', 'error_type': 'RunnerError'}))
        return 1
    finally:
        logging.disable(previous)


if __name__ == '__main__':
    sys.exit(main())
