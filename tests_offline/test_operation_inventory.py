"""Reviewed operation IDs vs actual installed SDK requests, not live acceptance."""
import csv
import io
import json
import unittest
from collections import Counter
from importlib import import_module
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests
from urllib3.response import HTTPResponse

from ci import check_api_docs as docs

ID = '11111111-1111-4111-8111-111111111111'
ROOT = 'https://fixture.invalid/api/2.0/'
DIRECT = 'https://direct.fixture.cloudsigma.com/api/2.0/'


def rows():
    with (docs.ROOT / 'operations.csv').open(encoding='utf-8', newline='') as stream:
        return list(csv.DictReader(stream))


def resolve(row):
    module, name, method = row['binding'].split('.')
    cls = getattr(import_module('cloudsigma.' + module), name)
    function = getattr(cls, method)
    if (not callable(function) or cls.__name__ != name
            or function.__qualname__ != row['owner'] + '.' + method):
        raise ValueError('binding replaced: ' + row['binding'])
    return cls, method


def invoke(row):
    """Small synthetic examples for route selection, not provider-valid definitions."""
    cls, method = resolve(row)
    operation = row['operation']
    auth = dict(username='fixture', password='synthetic')
    if method == '__init__':
        return cls(api_endpoint=ROOT, login_method='session', **auth)
    if method == 'upload':
        return cls(location='fixture', **auth).upload(io.BytesIO(b'image'), timeout=10)
    if method == 'download':
        return cls(location='fixture', **auth).download(ID, io.BytesIO(), timeout=10, max_bytes=10)
    resource = cls(api_endpoint=ROOT, login_method='basic', **auth)
    args = [ID] if '{id}' in operation else []
    if method in ('create', 'create_raw', 'calculate_raw', 'create_definition', 'update',
                  'add_ipsec_tunnel', 'edit_ipsec_tunnel', 'remove_ipsec_tunnel'):
        args.append('fixture@example.invalid' if cls.__name__ == 'Accounts' else {'name': 'example'})
    elif method == 'delete_many':
        args.append([ID])
    elif method == 'list_resource':
        args.append('servers')
    elif method == 'check_login_with_return_uuid':
        args.extend(['fixture', 'synthetic'])
    elif method == 'set_scheduler':
        args.append(ID)
    elif method == 'update_amount':
        args.append(2)
    elif method == 'export_traffic_events':
        return resource.export_traffic_events(ID, format=operation.split('=')[-1], max_bytes=1024)
    kwargs = {
        'create_backup': dict(name='example', request_id=ID, desired_configuration_version=1),
        'restore_backup': dict(backup_uuid=ID, desired_configuration_version=1),
        'delete_backup': dict(backup_uuid=ID),
        'edit_policy_objects': dict(operation='create', object={}, desired_configuration_version=1),
        'add_nat_address_forward': dict(name='example', external_address='192.0.2.1',
                                        target_address='192.0.2.2'),
        'remove_nat_address_forward': dict(name='example'),
        'add_openvpn_user': dict(username='example', password='synthetic-only'),
        'remove_openvpn_user': dict(username='example'),
        'bind_subscription': dict(subscription_id=1, expected_workflow_revision=2),
        'reconcile_ha': dict(request_uuid=ID, operation_uuid=ID),
        'update_traffic_reporting': dict(expected_revision=1, enabled=True, retention_days=2,
                                        max_events=2000),
        'download_openvpn_profile': dict(max_bytes=1024),
    }
    return getattr(resource, method)(*args, **kwargs.get(method, {}))


def reply(request, **kwargs):
    """Fake the adapter, after Requests has prepared the final URL."""
    url = urlsplit(request.url)
    query = parse_qs(url.query)
    response = requests.Response()
    response.request = request
    response.url = request.url
    response.status_code = 200
    response.headers['Allow'] = 'GET, POST'
    mime, body = 'application/json', b'{}'
    if query.get('do') in (['login'], ['logout'], ['check_login']):
        response.cookies.set('csrftoken', 'fixture')
        body = b''
    elif '/availability_groups/' in url.path:
        body = b'[]'
    elif url.path.endswith('/events/'):
        response.headers.update({'X-Next-Cursor': '1', 'X-Has-More': 'false',
                                 'X-Cursor-Gap': '0', 'X-Source-Gaps': '0'})
        mime, body = {
            'json': ('application/json', b'{"next_cursor":1,"has_more":false}'),
            'csv': ('text/csv', b'id,name\n1,example\n'),
            'ndjson': ('application/x-ndjson', b'{"id":1}\n'),
        }[query['format'][0]]
    elif url.path.endswith('/openvpn/profile/'):
        mime, body = 'application/x-openvpn-profile', b'client\nremote fixture.invalid\n'
    elif url.path.endswith('/download/'):
        mime, body = 'application/octet-stream', b'image'
    elif url.path.endswith('/upload/'):
        request.body.read(1024)
        mime, body = 'text/plain', ID.encode()
    response.headers['Content-Type'] = mime
    response.raw = HTTPResponse(body=io.BytesIO(body), preload_content=False)
    return response


class OperationInventoryTests(unittest.TestCase):
    def test_reviewed_inventory_and_evidence(self):
        snapshot = json.loads(docs.SNAPSHOT.read_bytes())
        self.assertEqual(docs.inventory_hash(), snapshot['operations_sha256'])
        self.assertEqual(docs.contract_order_hash(), snapshot['contract_order_sha256'])
        self.assertEqual(len(snapshot['pages']), 79)
        for page, digest in snapshot['pages'].items():
            self.assertTrue(docs.UPDATE.official_url(docs.UPDATE.BASE + page))
            self.assertRegex(digest, r'^[0-9a-f]{64}$')
        audited = rows()
        self.assertEqual(Counter(row['scope'] for row in audited),
                         {'current': 175, 'historical': 44, 'adjacent': 4})
        self.assertEqual(len(set(row['operation'] for row in audited)), len(audited))
        current = [row for row in audited if row['scope'] == 'current']
        self.assertEqual(Counter(row['binding_kind'] for row in current),
                         {'direct': 81, 'inherited': 94})
        self.assertEqual(Counter(row['audit_status'] for row in current),
                         {'direct': 45, 'inherited': 93, 'partial': 6, 'raw-only': 26, 'absent': 5})
        indexes = []
        for row in audited:
            self.assertTrue(row['basis'] and row['references'], row['operation'])
            if row['contract_indexes']:
                indexes.extend(int(i) for i in row['contract_indexes'].split(' | '))
            for reference in row['references'].split(' | '):
                page, _, anchor = reference.partition('#')
                if row['scope'] == 'historical':
                    self.assertRegex(page, r'^[a-zA-Z0-9_-]+\.json$')
                    source = json.loads((docs.ROOT / 'sources' / page).read_bytes())
                    self.assertIn(anchor, {block['anchor'] for block in source['blocks']})
                else:
                    self.assertIn(page, snapshot['pages'])
        contract = json.loads((docs.ROOT / 'contract.json').read_bytes())
        self.assertEqual(sorted(indexes), list(range(len(contract['operations']))))

    def test_all_reviewed_method_owners(self):
        for row in rows():
            if row['scope'] == 'current':
                with self.subTest(operation=row['operation']):
                    cls, _ = resolve(row)
                    kind = 'direct' if cls.__name__ == row['owner'] else 'inherited'
                    self.assertEqual(row['binding_kind'], kind)

    def test_historical_routes_are_archived_not_coverage(self):
        contract = json.loads((docs.ROOT / 'contract.json').read_bytes())['operations']
        for row in rows():
            if row['scope'] != 'historical':
                continue
            with self.subTest(operation=row['operation']):
                self.assertEqual((row['binding_kind'], row['binding'], row['owner']),
                                 ('retired', '', ''))
                self.assertTrue(row['notes'].startswith('Former SDK binding: '))
                mapping = contract[int(row['contract_indexes'])]['sdk_mapping']
                self.assertIn(mapping['status'], ('retired', 'unmapped'))
                self.assertEqual(mapping['symbols'], [])
                self.assertEqual(mapping['assertions'], [])

    def test_missing_or_substituted_symbol_is_rejected(self):
        from cloudsigma.virtual_router import VirtualRouter
        row = next(row for row in rows() if row['binding'] == 'virtual_router.VirtualRouter.start')
        with self.assertRaises(AttributeError):
            resolve(dict(row, binding='virtual_router.VirtualRouter.missing_method'))
        with patch.object(VirtualRouter, 'start', VirtualRouter.stop), self.assertRaises(ValueError):
            resolve(row)

    def test_document_changes_fail_without_network(self):
        snapshot = json.loads(docs.SNAPSHOT.read_bytes())
        pages = dict(snapshot['pages'])
        pages.pop('accounts.html')
        pages.update({'new.html': '0' * 64, 'index.html': '1' * 64})
        self.assertEqual(docs.changes(snapshot['pages'], pages),
                         {'added': ['new.html'], 'removed': ['accounts.html'], 'changed': ['index.html']})
        with patch.object(docs, 'fingerprints', return_value=pages), patch('sys.argv', ['check']), \
                patch('sys.stdout', new=io.StringIO()):
            self.assertEqual(docs.main(), 1)

    def test_every_current_request(self):
        for row in rows():
            if row['scope'] != 'current':
                continue
            with self.subTest(operation=row['operation'], binding=row['binding']), \
                    patch.object(requests.adapters.HTTPAdapter, 'send', side_effect=reply) as send:
                invoke(row)
                send.assert_called_once()
                request = send.call_args.args[0]
                verb, target = row['operation'].split()
                route, _, query = target.partition('?')
                route = route.format(id=ID, resource_type='servers')
                base = DIRECT if row['binding'].startswith(('drive_upload.', 'drive_download.')) else ROOT
                self.assertEqual((request.method, request.url.partition('?')[0]), (verb, base + route[1:]))
                actual = parse_qs(urlsplit(request.url).query, keep_blank_values=True)
                expected = parse_qs(query)
                if route.endswith('/events/') and not expected:
                    expected = {'format': ['json']}
                self.assertEqual({key: actual[key] for key in ('do', 'format') if key in actual}, expected)
                if verb == 'POST' and route.endswith('/ha/'):
                    self.assertEqual(json.loads(request.body)['action'], 'reconcile')
