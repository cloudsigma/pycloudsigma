"""Probe required QA reads independently without following redirects or printing bodies."""

import json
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
    """Return a non-sensitive shape summary for a JSON response."""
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
            'message': 'QA credentials and the fixed Next QA endpoint are required',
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


def main():
    result = probe()
    print(json.dumps(result, sort_keys=True))
    return 1 if result['status'] == 'failed' else 0


if __name__ == '__main__':
    sys.exit(main())
