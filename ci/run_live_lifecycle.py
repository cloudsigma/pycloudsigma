"""Bounded QA lifecycles using the installed SDK and exclusively owned objects.

This runner deliberately does not discover the legacy acceptance suite. In
particular its tag setup removes account-wide resources. Only the fresh IDs
acknowledged by this process are eligible for mutation or cleanup here.
"""
import hashlib
import json
import logging
import math
import os
import signal
import sys
import time
import uuid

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


def _bounded_body(response):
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
    if data is False:
        data = response.raw.read(MAX_BYTES + 1)
    _require(isinstance(data, bytes) and len(data) <= MAX_BYTES
             and (length is None or int(length) == len(data)))
    response._content, response._content_consumed = data, True
    response.encoding = 'utf-8'
    return data


class _CleanupEvidence:
    """Last cleanup call only. Never infer a response from an SDK exception."""
    responses = {'pre_read': 'pre_response', 'delete_invoked': 'delete_response',
                 'absence_read': 'absence_response'}
    reasons = ('no_response', 'framing', 'headers', 'status', 'body', 'mime',
               'absence_shape', 'sdk', 'ownership_or_isolation', 'already_absent',
               'not_converged')

    def __init__(self):
        self.phase = self.reason = self.status = self.delete_status = None

    def start(self, phase):
        self.phase, self.reason, self.status = phase, 'no_response', None

    def hook(self, response, **kwargs):
        if self.phase is None:
            return _wire(response, **kwargs)
        self.phase = self.responses.get(self.phase, self.phase)
        self.status = response.status_code
        _wire(response, evidence=self, **kwargs)
        self.reason = 'sdk'
        if self.phase == 'delete_response':
            self.delete_status = self.status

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


def _wire(response, *, evidence=None, **kwargs):
    reason = 'framing'
    try:
        data = _bounded_body(response)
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
    in-memory resource in offline tests. It is never allowed to list objects or
    adopt an existing one, even if an earlier run used a similar name.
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
            with requests.Session() as session:
                session.headers['Accept-Encoding'] = 'identity'
                session.stream = True
                client = factory(**common, session=session)
                evidence = _CleanupEvidence()
                client.attach_response_hook(evidence.hook)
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
