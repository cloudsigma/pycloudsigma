"""Exercise the installed candidate against only invented records, never NEXT."""
import json
from pathlib import Path
import sys


def offline(event, args):
    if event.startswith('socket.'):
        raise PermissionError('network forbidden in replay')


if __name__ == '__main__':
    sys.addaudithook(offline)

import requests
import cloudsigma
import cloudsigma.errors
import cloudsigma.resource
import cloudsigma.virtual_router

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci.next_contract import HOST, PREFIX, ROUTES, VERSION, valid

BASE = 'https://' + HOST + PREFIX
CLIENTS = {
    'profile': cloudsigma.resource.Profile,
    'virtual_routers': cloudsigma.virtual_router.VirtualRouter,
    'capabilities': cloudsigma.resource.Capabilities,
    'locations': cloudsigma.resource.Locations,
    'usage': cloudsigma.resource.Usage,
}


class Synthetic(requests.adapters.BaseAdapter):
    def __init__(self, route, status, body):
        self.url = BASE + ROUTES[route]
        self.status = status
        self.body = body
        self.calls = 0

    def send(self, request, **kwargs):
        self.calls += 1
        if (self.calls != 1 or request.method != 'GET' or request.url != self.url
                or request.body is not None or kwargs['verify'] is not True or kwargs['proxies']
                or request.headers.get('Authorization') != 'Basic ZGVtbzpkZW1v'):
            raise AssertionError('unexpected candidate request')
        response = requests.Response()
        response.status_code = self.status
        response._content = json.dumps(self.body).encode()
        response.headers['Content-Type'] = 'application/json'
        response.headers['X-Request-ID'] = 'synthetic'
        response.request = request
        return response

    def close(self):
        pass


def exercise(route, body, status=200, error=None):
    adapter = Synthetic(route, status, body)
    with requests.Session() as session:
        session.trust_env = False
        session.adapters.clear()
        session.mount('https://', adapter)
        client = CLIENTS[route](api_endpoint=BASE, username='demo', password='demo',
                                login_method='basic', session=session, trust_env=False,
                                retry_attempts=1, timeout=12)
        try:
            result = client.get() if route == 'profile' else client.list({'limit': 1})
        except cloudsigma.errors.ApiClientError as exc:
            if (type(exc) is not error or exc.status_code != status
                    or getattr(exc, 'response_request_id', exc.request_id) != 'synthetic'):
                raise AssertionError('incorrect error decoding') from None
        else:
            if error or not valid(route, body) or result != body.get('objects', body):
                raise AssertionError('incorrect response decoding')
        if adapter.calls != 1:
            raise AssertionError('expected exactly one request')


def replay(version):
    if (version != VERSION or 'site-packages' not in Path(cloudsigma.__file__).parts
            or set(CLIENTS) != set(ROUTES)):
        raise RuntimeError('candidate does not match installed contract')
    exercise('profile', {'email': 'example@example.invalid'})
    exercise('capabilities', {'drives': {'example': {'size': [1, 2]}}})
    for route in ('locations', 'usage', 'virtual_routers'):
        for rows in ([], [{'uuid': 'synthetic', 'nested': {'value': 1}}]):
            exercise(route, {'meta': {'limit': 1, 'total_count': len(rows)}, 'objects': rows})
    for route in ROUTES:
        for status, error in ((401, cloudsigma.errors.AuthError),
                              (403, cloudsigma.errors.PermissionError),
                              (429, cloudsigma.errors.ClientError),
                              (503, cloudsigma.errors.ServerError)):
            exercise(route, {'error': 'synthetic'}, status, error)
    print(VERSION, 'installed SDK synthetic contract passed')


if __name__ == '__main__':
    replay(sys.argv[1])
