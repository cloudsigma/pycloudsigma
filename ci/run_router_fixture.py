"""Manual NEXT router comparison. See docs/router-fixture.md before use."""

import json
import logging
import math
import os
from pathlib import Path
import signal
import stat
import sys
import time
import uuid
import warnings

if __name__ == '__main__':
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ['CLOUDSIGMA_CONFIG'] = os.devnull
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings('ignore')

import requests
from cloudsigma import conf
from cloudsigma.resource import Profile
from cloudsigma.virtual_router import VirtualRouter

BASE = 'https://next.cloudsigma.com/api/2.0/'
TIMEOUT = (4, 10)
MAX_BYTES = 512 * 1024
ROUTES = {
    'application-catalogue/': 'application_catalogue',
    'backups/': 'list_backups',
    'ha/': 'ha_status',
    'ipsec/capabilities/': 'ipsec_capabilities',
    'ipsec/status/': 'ipsec_status',
    'policy-objects/': 'policy_objects',
    'resource-profile/': 'resource_profile',
    'routing/status/': 'routing_status',
    'service-capabilities/': 'service_capabilities',
    'traffic-reporting/': 'traffic_reporting',
}
ACK = 'NEXT:owned-isolated-synthetic-no-cost:ten-reads'


class Stop(Exception):
    pass


def require(condition):
    if not condition:
        raise Stop()


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items))
    return obj


def finite(token):
    value = float(token)
    require(math.isfinite(value))
    return value


def validate_response(value, *, record=False, feature_map=False, feature=False):
    """Reject even partial error records before IPsec singleton unwrapping."""
    if record:
        require(isinstance(value, dict) and
                {k.strip().casefold() for k in value} - {'message', 'code', 'status', 'success'})
    if isinstance(value, dict):
        for key, child in value.items():
            marker = key.strip().casefold()
            require(marker not in {'error', 'errors', 'exception', 'traceback', 'error_message',
                                   'error_type', 'error_point', 'detail'})
            if marker == 'success':
                require(child is True)
            elif marker == 'unsupported':
                require(child is False)
            elif marker == 'supported':
                # Only a named feature inside a capability map can be disabled.
                # Never grant that exception to an envelope or objects row.
                require(child is True or (feature and child is False))
            elif marker == 'status' and (record or isinstance(child, str)):
                require(isinstance(child, str) and child.strip() and child.strip().casefold() not in
                        ('error', 'unsupported', 'failed', 'failure'))
            if marker == 'objects':
                require(key == marker and isinstance(child, list))
                for item in child:
                    validate_response(item, record=True)
            else:
                validate_response(child, feature=feature_map,
                                  feature_map=marker in ('services', 'features', 'capabilities'))
    elif isinstance(value, list):
        for item in value:
            validate_response(item, record=isinstance(item, dict))


def check_settings(value):
    require(type(value.get('revision')) is int and value['revision'] >= 0)
    for key in value:
        marker = key.strip().casefold()
        require(marker not in ('events', 'summary', 'next_cursor', 'objects'))
        if marker in ('enabled', 'revision', 'retention_days', 'max_events'):
            require(key == marker)
    if 'enabled' in value:
        require(type(value['enabled']) is bool)
    for field, low, high in (('retention_days', 1, 30), ('max_events', 1000, 100000)):
        if field in value:
            require(type(value[field]) is int and low <= value[field] <= high)


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(',', ':'))


def approval(stream):
    info = os.fstat(stream.fileno())
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= 1024)
    contents = stream.read(1025)
    require(len(contents) == info.st_size)
    data = json.loads(contents, object_pairs_hook=unique)
    require(set(data) == {'approval', 'account', 'router', 'expires'})
    require(data['approval'] == ACK and type(data['expires']) is int)
    require(180 < data['expires'] - time.time() <= 900)
    for key in ('account', 'router'):
        value = data[key]
        require(isinstance(value, str) and str(uuid.UUID(value)) == value and uuid.UUID(value).int)
    require(data['account'] != data['router'])
    return data


class Guard(requests.Session):
    """Validate prepared SDK and raw requests; never let requests follow Location."""

    def __init__(self, url, auth, before_send):
        super().__init__()
        self.url, self.before_send = url, before_send
        self.trust_env = self.used = False
        self.headers['Accept-Encoding'] = 'identity'
        self.expected = requests.Request('GET', url, auth=auth).prepare().headers['Authorization']
        self.status = self.wire = None

    def send(self, request, **options):
        require(not self.used and not self.trust_env and request.method == 'GET')
        require(request.url == self.url and request.body is None and 'Host' not in request.headers)
        require(request.headers.get('Authorization') == self.expected and 'Cookie' not in request.headers)
        require(not options.get('proxies') and not options.get('cert') and options['verify'] is True)
        require(options['allow_redirects'] is False and options['timeout'] == TIMEOUT)
        adapter = self.get_adapter(self.url)
        require(adapter.max_retries.total == 0)
        self.used = True
        self.before_send()
        # Bypass Session.send's redirect preparation (can consume an unbounded body).
        with adapter.send(request, stream=True, timeout=TIMEOUT, verify=True, proxies={}) as resp:
            self.status = resp.status_code
            require(self.status == 200 and 'Retry-After' not in resp.headers)
            require(int(resp.headers.get('X-RateLimit-Remaining', '1')) > 0)
            require(resp.headers.get('Content-Encoding', 'identity').lower() == 'identity')
            require(resp.headers['Content-Type'].partition(';')[0].strip().lower() == 'application/json')
            content = resp.raw.read(MAX_BYTES + 1, decode_content=False)
            require(0 < len(content) <= MAX_BYTES)
            require(int(resp.headers.get('Content-Length', len(content))) == len(content))
            self.wire = json.loads(content.decode('utf-8'), object_pairs_hook=unique,
                                   parse_constant=finite, parse_float=finite)
            resp._content, resp._content_consumed = content, True
            return resp


def check(data, auth):
    calls = 0
    started = time.monotonic()
    target = data['router']
    require(data['approval'] == ACK and str(uuid.UUID(target)) == target and uuid.UUID(target).int)

    def before_send():
        nonlocal calls
        if calls:
            time.sleep(0.65)
        require(calls < 24 and time.monotonic() - started < 180 and time.time() < data['expires'])
        calls += 1

    def pair(path, cls, method, *args):
        url = BASE + path
        with Guard(url, auth, before_send) as raw, Guard(url, auth, before_send) as sdk:
            try:
                obj = cls(api_endpoint=BASE, username=auth[0], password=auth[1], login_method='basic',
                          session=sdk, timeout=TIMEOUT, retry_attempts=1, trust_env=False)
                require(obj.c._session is sdk and not obj.c.request_log_level and not obj.c.response_hook)
                raw.get(url, auth=auth, timeout=TIMEOUT, allow_redirects=False,
                        headers={'content-type': 'application/json', 'user-agent': 'CloudSigma turlo client'})
                result = getattr(obj, method)(*args)
                require(raw.status == sdk.status == 200)
                expected = raw.wire
                require(isinstance(expected, (dict, list)) and expected != {})
                if isinstance(expected, list):
                    require(method in ('list_backups', 'application_catalogue', 'ipsec_status'))
                    require(all(isinstance(item, dict) for item in expected))
                if method == 'ha_status':
                    require(type(expected.get('enabled')) is bool)
                if method == 'traffic_reporting':
                    check_settings(expected)
                require(canonical(expected) == canonical(sdk.wire))
                validate_response(expected, record=isinstance(expected, dict))
                if method.startswith('ipsec_') and isinstance(expected, dict) and 'objects' in expected:
                    rows = expected['objects']
                    expected = rows[0] if len(rows) == 1 else rows
                    validate_response(result, record=isinstance(result, dict))
                require(canonical(result) == canonical(expected))
                return result
            except Exception:
                print(method, 'failed', raw.status, sdk.status, flush=True)
                raise Stop() from None

    profile = pair('profile/', Profile, 'get')
    require(isinstance(profile, dict) and profile.get('uuid') == data['account'])
    del profile
    page = pair('virtual_routers/?limit=1', VirtualRouter, 'list_raw', {'limit': 1})
    require(set(page) == {'meta', 'objects'})
    meta = page['meta']
    require(isinstance(meta, dict) and set(meta) <= {'limit', 'offset', 'total_count', 'next', 'previous'})
    require(canonical([meta['limit'], meta['offset'], meta['total_count']]) == '[1,0,1]')
    require(meta.get('next') is None and meta.get('previous') is None)
    router, = page['objects']
    require(router['uuid'] == target)
    if 'owner' in router:
        require(router['owner']['uuid'] == data['account'])
    del page, meta, router
    for suffix, method in ROUTES.items():
        pair('virtual_routers/' + target + '/' + suffix, VirtualRouter, method, target)
        print(method, 'paired 200', flush=True)
    require(calls == 24)


def main():
    try:
        require(sys.flags.isolated and len(sys.argv) == 1 and sys.stderr.isatty())
        require(not {'CI', 'GITHUB_ACTIONS', 'GITHUB_EVENT_NAME', 'SSLKEYLOGFILE'}.intersection(os.environ))
        require('site-packages' in Path(conf.__file__).resolve().parts)
        require(conf.CONFIG_LOCATION == os.devnull and not conf.config)
        data = approval(sys.stdin.buffer)
        auth = tuple(os.environ.pop('CLOUDSIGMA_QA_' + key) for key in ('USERNAME', 'PASSWORD'))
        require(all(auth))
        signal.alarm(180)
        check(data, auth)
        print('ten router pairs passed')
        return 0
    except (Exception, KeyboardInterrupt):
        print('router fixture stopped; no complete qualification')
        return 1


if __name__ == '__main__':
    sys.exit(main())
