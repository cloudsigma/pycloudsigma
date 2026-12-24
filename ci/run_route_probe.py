"""Probe required QA reads independently without following redirects or printing bodies."""

import json
import logging
import os
import sys
import time
from urllib.parse import urljoin

import requests


ENDPOINT = os.environ.get(
    'CLOUDSIGMA_QA_ENDPOINT',
    'https://next.cloudsigma.com/api/2.0/',
)
ALLOWED_ENDPOINT = 'https://next.cloudsigma.com/api/2.0/'
USERNAME = os.environ.get('CLOUDSIGMA_QA_USERNAME')
PASSWORD = os.environ.get('CLOUDSIGMA_QA_PASSWORD')

CONFIG_MESSAGE = 'QA credentials and the fixed Next QA endpoint are required'
ROUTES = (
    ('api_root', ''),
    ('capabilities', 'capabilities/'),
    ('cloud_status', 'cloud_status/'),
    ('virtual_routers', 'virtual_routers/'),
)


def _router_page(response):
    try:
        page = response.json()
    except ValueError:
        return False
    return (isinstance(page, dict) and isinstance(page.get('meta'), dict)
            and isinstance(page.get('objects'), list)
            and all(isinstance(item, dict) for item in page['objects']))


def _shape(response):
    """Private diagnostics; Content-Type must not reach the public receipt."""
    content_type = response.headers.get('Content-Type', '')
    if 'json' not in content_type.lower():
        return {'content_type': content_type or None}
    try:
        value = response.json()
    except (ValueError, requests.exceptions.JSONDecodeError):
        return {'content_type': content_type, 'json': 'invalid'}
    if isinstance(value, dict):
        return {'content_type': content_type, 'type': 'dict', 'key_count': len(value)}
    if isinstance(value, list):
        return {'content_type': content_type, 'type': 'list', 'count': len(value)}
    return {'content_type': content_type, 'type': type(value).__name__}


def _url(path):
    endpoint = ENDPOINT if ENDPOINT.endswith('/') else ENDPOINT + '/'
    return urljoin(endpoint, path)


def probe(session=None):
    """Require each read and validate the raw modern router envelope."""
    if not USERNAME or not PASSWORD or ENDPOINT != ALLOWED_ENDPOINT:
        return {
            'status': 'failed',
            'error_type': 'ConfigurationError',
            'message': CONFIG_MESSAGE,
            'checks': [],
        }
    client = session or requests.Session()
    client.auth = (USERNAME, PASSWORD)
    client.trust_env = False
    checks = []
    for name, path in ROUTES:
        url = _url(path)
        started = time.monotonic()
        try:
            # Limit collection reads to one object. No pagination is followed.
            params = {'limit': 1} if name == 'virtual_routers' else None
            response = client.get(
                url,
                headers={'Accept': 'application/json'},
                timeout=15,
                allow_redirects=False,
                params=params,
            )
        except requests.RequestException as exc:
            checks.append({
                'name': name,
                'path': path,
                'status': 'transport_error',
                'error_type': type(exc).__name__,
                'elapsed_ms': round((time.monotonic() - started) * 1000),
            })
            continue
        if response.status_code in (401, 403):
            status = 'authentication_or_permission_failure'
        elif response.status_code != 200:
            status = 'unexpected_redirect' if 300 <= response.status_code < 400 else (
                'unexpected_provider_error' if response.status_code >= 500 else
                'unexpected_http_status')
        elif name == 'virtual_routers' and not _router_page(response):
            status = 'invalid_collection'
        else:
            status = 'passed'
        checks.append({
            'name': name,
            'path': path,
            'status': status,
            'status_code': response.status_code,
            'allow': response.headers.get('Allow'),
            'content_type': response.headers.get('Content-Type'),
            'request_id': response.headers.get('X-REQUEST-ID'),
            'location_present': bool(response.headers.get('Location')),
            'shape': _shape(response),
            'elapsed_ms': round((time.monotonic() - started) * 1000),
        })
    failures = sum(item['status'] != 'passed' for item in checks)
    if session is None:
        client.close()
    return {
        'endpoint': ENDPOINT,
        'status': 'failed' if failures else 'passed',
        'checks': checks,
        'failed': failures,
    }


def _public_result(result):
    """Keep the private probe's headers out of stdout, including nested shape."""
    public = {'status': result['status'], 'checks': []}
    if result.get('endpoint') == ALLOWED_ENDPOINT:
        public['endpoint'] = ALLOWED_ENDPOINT
    if 'failed' in result:
        public['failed'] = result['failed']
    if result.get('error_type') == 'ConfigurationError':
        public.update(error_type='ConfigurationError', message=CONFIG_MESSAGE)
    for item in result['checks']:
        # Names and paths come only from ROUTES, not from response URLs.
        name = item['name']
        check = {'name': name, 'path': dict(ROUTES)[name], 'status': item['status'],
                 'elapsed_ms': item['elapsed_ms']}
        if 'location_present' in item:
            check['location_present'] = item['location_present'] is True
        code = item.get('status_code')
        if type(code) is int and 100 <= code <= 599:
            check['status_code'] = code
        if 'error_type' in item:
            kind = item['error_type']
            known = ('Timeout', 'ReadTimeout', 'ConnectTimeout', 'SSLError',
                     'ConnectionError', 'ProxyError', 'ChunkedEncodingError')
            check['error_type'] = kind if kind in known else 'RequestException'
        if 'shape' in item:
            shape = item['shape']
            check['shape'] = {key: shape[key] for key in ('count', 'key_count')
                              if key in shape}
            if shape.get('json') == 'invalid':
                check['shape']['json'] = 'invalid'
            if shape.get('type') in ('dict', 'list', 'str', 'int', 'float',
                                     'bool', 'NoneType'):
                check['shape']['type'] = shape['type']
        public['checks'].append(check)
    return public


def main():
    # Transport warnings can include URLs and malformed response headers.
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        result = _public_result(probe())
    except Exception:
        result = {'status': 'failed', 'error_type': 'ProbeError', 'checks': []}
    finally:
        logging.disable(previous)
    print(json.dumps(result, sort_keys=True))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    sys.exit(main())
