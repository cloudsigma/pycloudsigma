import json
import unittest

import requests

from cloudsigma.resource import RemoteSnapshot, Snapshot
from cloudsigma.virtual_router import VirtualRouter


class Wire:
    def __init__(self, body):
        self.body = body
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = requests.Response()
        response.status_code = 201
        response._content = json.dumps(self.body).encode()
        response.headers['X-REQUEST-ID'] = 'fixture-request'
        response.request = requests.Request(method, url).prepare()
        return response

    def __getattr__(self, name):
        return lambda url, **kwargs: self.request(name.upper(), url, **kwargs)


class ResourceCreateContractTests(unittest.TestCase):
    def check_bare_create(self, cls, route):
        resource = cls(api_endpoint='https://fixture.invalid/api/2.0/',
                       username='fixture', password='fixture', login_method='basic')
        wire = Wire({'objects': [{'uuid': 'fixture-id'}]})
        resource.c._session = wire
        definition = {'type': 'fixture', 'configuration': {'enabled': True}}
        self.assertEqual(resource.create_definition(definition),
                         {'uuid': 'fixture-id'})
        self.assertEqual(len(wire.calls), 1)
        method, url, kwargs = wire.calls[0]
        self.assertEqual(method, 'POST')
        self.assertEqual(url, 'https://fixture.invalid/api/2.0/' + route + '/')
        self.assertEqual(json.loads(kwargs['data']), definition)

    def test_snapshot_uses_documented_bare_body_and_path(self):
        self.check_bare_create(Snapshot, 'snapshots')

    def test_remote_snapshot_keeps_declared_route_and_bare_body(self):
        self.check_bare_create(RemoteSnapshot, 'remotesnapshots')

    def test_modern_router_uses_documented_bare_body_and_path(self):
        self.check_bare_create(VirtualRouter, 'virtual_routers')


if __name__ == '__main__':
    unittest.main()
