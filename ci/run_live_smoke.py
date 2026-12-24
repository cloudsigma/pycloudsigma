"""Read-only authenticated smoke checks for the next CloudSigma QA account.

The runner intentionally performs no create, update, delete, action, upload,
or websocket operations. It emits only check names, result state and
HTTP error status; response bodies and credentials are never printed.
"""
import json
import os
import sys

from cloudsigma import errors, resource
from cloudsigma.virtual_router import VirtualRouter


ENDPOINT = os.environ.get(
    'CLOUDSIGMA_QA_ENDPOINT',
    'https://next.cloudsigma.com/api/2.0/',
)
USERNAME = os.environ.get('CLOUDSIGMA_QA_USERNAME')
PASSWORD = os.environ.get('CLOUDSIGMA_QA_PASSWORD')


def _shape(value):
    if isinstance(value, list):
        return {'type': 'list', 'count': len(value)}
    if isinstance(value, dict):
        return {'type': 'dict', 'key_count': len(value)}
    return {'type': type(value).__name__}


def main():
    if not USERNAME or not PASSWORD:
        print(json.dumps({
            'status': 'failed',
            'error_type': 'ConfigurationError',
        }, sort_keys=True))
        return 2

    common = {
        'api_endpoint': ENDPOINT,
        'username': USERNAME,
        'password': PASSWORD,
        'login_method': 'basic',
        'timeout': 15,
    }
    checks = []

    def check(name, operation, allow_404=False):
        result = {'name': name, 'status': 'failed'}
        try:
            operation()
        except errors.ApiClientError as exc:
            code = exc.status_code
            if type(code) is int and 100 <= code <= 599:
                result['status_code'] = code
                if allow_404 and isinstance(exc, errors.ClientError) and code == 404:
                    result['status'] = 'skipped'
        except Exception:
            # Never serialize transport exceptions, which may contain credentials.
            pass
        else:
            result['status'] = 'passed'
        checks.append(result)

    check('profile.get', lambda: resource.Profile(**common).get())
    check('locations.list', lambda: resource.Locations(**common).list({'limit': 1}))
    check('capabilities.list', lambda: resource.Capabilities(**common).list({'limit': 1}))
    check('usage.list', lambda: resource.Usage(**common).list({'limit': 1}))
    check('virtualrouters.list', lambda: resource.VirtualRouters(**common).list({'limit': 1}))
    check('virtual_routers.list', lambda: VirtualRouter(**common).list({'limit': 1}))
    check(
        'vpn_tunnels.list',
        lambda: resource.VpnTunnels(**common).list({'limit': 1}),
        allow_404=True,
    )

    failed = [item for item in checks if item['status'] == 'failed']
    print(json.dumps({
        'checks': checks,
        'passed': sum(item['status'] == 'passed' for item in checks),
        'skipped': sum(item['status'] == 'skipped' for item in checks),
        'failed': len(failed),
    }, sort_keys=True))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
