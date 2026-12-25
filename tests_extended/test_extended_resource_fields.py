"""Synthetic, installed-SDK field contracts across ACL/network/scheduler/snapshot routes."""
import json
import unittest
from contextlib import contextmanager
from urllib.parse import parse_qsl, urlsplit
from unittest.mock import patch

import requests

from cloudsigma import errors
from cloudsigma.resource import Acls, BackupScheduler, IP, RemoteSnapshot, Snapshot, VLAN

BASE = 'https://fixture.invalid/api/2.0/'


def page(*items, offset=0, total=None):
    return {'meta': {'limit': 2, 'offset': offset,
                     'total_count': len(items) if total is None else total},
            'objects': list(items)}


class FieldAdapterTests(unittest.TestCase):
    def setUp(self):
        self.session = requests.Session()
        self.addCleanup(self.session.close)
        self.adapter = self.session.get_adapter(BASE)
        config = dict(api_endpoint=BASE, username='fixture', password='synthetic',
                      login_method='basic', session=self.session, retry_attempts=3)
        self.acls = Acls(**config)
        self.schedulers = BackupScheduler(**config)
        self.ips = IP(**config)
        self.vlans = VLAN(**config)
        self.remote = RemoteSnapshot(**config)
        self.local = Snapshot(**config)

    @contextmanager
    def wire(self, method, verb, path, *replies, query=None, body=None):
        obj, name = method.__self__, method.__name__
        pending = iter(replies)

        def send(request, **kwargs):
            reply = next(pending, None)
            self.assertIsNotNone(reply, 'unexpected extra dispatch')
            self.assertEqual(request.method, verb)
            url = urlsplit(request.url)
            self.assertEqual(url._replace(query='').geturl(), BASE.rstrip('/') + '/' + path.lstrip('/'))
            self.assertCountEqual(parse_qsl(url.query, keep_blank_values=True),
                                  [(k, str(v)) for k, v in (query or {}).items()])
            if body is None:
                self.assertIsNone(request.body)
            else:
                self.assertEqual(json.loads(request.body), body)
            response = requests.Response()
            response.request = request
            response.url = request.url
            response.status_code = reply[0]
            response.headers['Content-Type'] = 'application/json'
            response.headers['X-REQUEST-ID'] = 'synthetic-fields'
            response._content = (b'' if reply[1] is None else json.dumps(reply[1]).encode())
            return response

        with patch.object(obj, name, wraps=method) as called, \
                patch.object(self.adapter, 'send', side_effect=send) as sent:
            yield called
            self.assertEqual(called.call_count, len(replies))
            self.assertEqual(sent.call_count, len(replies))

    def test_acl_grantee_resource_and_rule_preserve_false_and_empty(self):
        acl = {'uuid': 'acl-1', 'name': '', 'owner': {'uuid': 'owner-1'},
               'grantees': [{'uuid': 'grantee-1', 'email': '',
                             'resource_uri': {'uuid': 'grantee-1',
                                              'resource_uri': '/api/2.0/user/grantee-1/'}}],
               'rules': [{'permission': 'read'}], 'tags': [], 'meta': {'enabled': False}}
        with self.wire(self.acls.list_raw, 'GET', 'acls/', (200, page(acl)),
                       query={'limit': 0}) as call:
            got = call()
        item = got['objects'][0]
        self.assertEqual(item['grantees'][0]['uuid'],
                         item['grantees'][0]['resource_uri']['uuid'])
        self.assertEqual(item['grantees'][0]['resource_uri']['resource_uri'],
                         '/api/2.0/user/grantee-1/')
        self.assertEqual(item['rules'], [{'permission': 'read'}])
        self.assertEqual(item['name'], '')
        self.assertIs(item['meta']['enabled'], False)
        self.assertEqual(item['tags'], [])

    def test_scheduler_detail_retention_calendar_and_collection_join(self):
        summary = {'uuid': 'sched-1', 'resource_uri': '/api/2.0/backupschedulers/sched-1/',
                   'owner': {'uuid': 'owner-1'}, 'type': 'snapshot', 'is_enabled': False,
                   'is_default': False, 'remote_location': '', 'name': 'nightly'}
        detail = dict(summary, grantees=[], permissions=[], tags=[],
                      user_timezone='Etc/UTC', orchestrator_timezone='',
                      incremental_backup={'day_of_week': ['mon', 'fri'],
                                          'start_time': {'hour': 0, 'minute': 0},
                                          'repeat': {'hour': '', 'minute': ''}},
                      initial_backup={}, retention_policy={'name': 'keep', 'rules': [
                          {'period': 'days', 'quantity': 0, 'time_option': 0}]},
                      enable_backup_policy_notifications=False,
                      enable_retention_policy_notifications=True)
        with self.wire(self.schedulers.list_raw, 'GET', 'backupschedulers/',
                       (200, page(summary, total=1)), query={'type': 'snapshot', 'limit': 2, 'offset': 0}) as list_call:
            rows = list_call({'type': 'snapshot', 'limit': 2, 'offset': 0})['objects']
        with self.wire(self.schedulers.get, 'GET', 'backupschedulers/sched-1/',
                       (200, detail)) as get_call:
            got = get_call(rows[0]['uuid'])
        self.assertEqual(got['uuid'], rows[0]['uuid'])
        self.assertIs(got['is_enabled'], False)
        self.assertEqual(got['incremental_backup']['start_time'], {'hour': 0, 'minute': 0})
        self.assertEqual(got['retention_policy']['rules'][0]['quantity'], 0)
        self.assertEqual(got['retention_policy']['rules'][0]['time_option'], 0)
        self.assertEqual(got['user_timezone'], 'Etc/UTC')
        self.assertEqual(got['grantees'], [])
        self.assertIs(got['enable_backup_policy_notifications'], False)

    def test_ip_and_vlan_parent_subscription_and_server_distinctions(self):
        owner = {'uuid': 'owner-2', 'resource_uri': '/api/2.0/user/owner-2/'}
        ip = {'uuid': '192.0.2.10', 'owner': owner, 'server': None,
              'subscription': {'id': 0, 'resource_uri': '/api/2.0/subscriptions/0/'},
              'gateway': '192.0.2.1', 'netmask': 0, 'nameservers': [], 'tags': []}
        vlan = {'uuid': 'vlan-1', 'owner': owner,
                'subscription': {'id': 12, 'resource_uri': '/api/2.0/subscriptions/12/'},
                'servers': [{'uuid': 'server-1', 'resource_uri': '/api/2.0/servers/server-1/'}],
                'bottom_vlan_tag': None, 'tags': []}
        with self.wire(self.ips.list_detail_raw, 'GET', 'ips/detail/', (200, page(ip)),
                       query={'limit': 0}) as read_ip:
            i = read_ip()['objects'][0]
        with self.wire(self.vlans.list_detail_raw, 'GET', 'vlans/detail/', (200, page(vlan)),
                       query={'limit': 0}) as read_vlan:
            v = read_vlan()['objects'][0]
        self.assertEqual(i['owner']['uuid'], v['owner']['uuid'])
        self.assertIsNone(i['server'])
        self.assertEqual(i['subscription']['id'], 0)
        self.assertEqual(i['netmask'], 0)
        self.assertEqual(i['nameservers'], [])
        self.assertEqual(v['servers'][0]['uuid'], 'server-1')
        self.assertIsNone(v['bottom_vlan_tag'])
        self.assertEqual(v['subscription']['resource_uri'], '/api/2.0/subscriptions/12/')

    def test_remote_snapshot_route_filter_and_child_parent_are_not_local_route(self):
        item = {'uuid': 'remote-1', 'drive': {'uuid': 'drive-1'}, 'allocated_size': 0,
                'status': 'available', 'tags': [], 'meta': {'retained': False}}
        with self.wire(self.remote.list_detail_raw, 'GET', 'remotesnapshots/detail/',
                       (200, page(item, offset=2, total=3)),
                       query={'drive': 'drive-1', 'limit': 2, 'offset': 2}) as read:
            rows = read({'drive': 'drive-1', 'limit': 2, 'offset': 2})['objects']
        with self.wire(self.remote.get, 'GET', 'remotesnapshots/remote-1/',
                       (200, item)) as get:
            detail = get(rows[0]['uuid'])
        self.assertEqual(detail['drive']['uuid'], 'drive-1')
        self.assertIs(type(detail['allocated_size']), int)
        self.assertEqual(detail['allocated_size'], 0)
        self.assertIs(detail['meta']['retained'], False)
        self.assertEqual(detail['tags'], [])

    def test_remote_definition_dispatches_declared_route_and_never_replays_errors(self):
        body = {'drive': 'drive-1', 'name': 'synthetic-remote', 'meta': {'flag': False}}
        for status, exception in ((403, errors.PermissionError), (409, errors.ClientError),
                                  (429, errors.ClientError), (503, errors.ServerError)):
            with self.subTest(status=status), self.wire(
                    self.remote.create_definition, 'POST', 'remotesnapshots/',
                    (status, {'error': 'synthetic refusal'}), body=body) as create:
                with self.assertRaises(exception) as caught:
                    create(body)
                self.assertEqual(caught.exception.status_code, status)
                self.assertEqual(caught.exception.request_id, 'synthetic-fields')
        # Same shape against the local endpoint is a separate binding, not a fallback.
        with self.wire(self.local.create_definition, 'POST', 'snapshots/',
                       (201, {'objects': [{'uuid': 'local-1', 'drive': {'uuid': 'drive-1'}}]}),
                       body=body) as create:
            result = create(body)
        self.assertEqual(result['uuid'], 'local-1')
        self.assertEqual(result['drive']['uuid'], 'drive-1')


if __name__ == '__main__':
    unittest.main()
