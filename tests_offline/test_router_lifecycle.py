"""Offline wire contracts for the modern router, not legacy /virtualrouters/."""
import json
import unittest
from copy import deepcopy

import requests

from cloudsigma import errors
from cloudsigma.virtual_router import VirtualRouter


ROOT = 'https://fixture.invalid/api/2.0/'
ROUTERS = ROOT + 'virtual_routers/'
ROUTER = ROUTERS + 'router-1/'
REQUEST = '11111111-1111-4111-8111-111111111111'
OPERATION = '22222222-2222-4222-8222-222222222222'


class Wire(requests.adapters.BaseAdapter):
    def __init__(self):
        self.calls = []
        self.replies = []

    def send(self, request, **kwargs):
        self.calls.append(request)
        status, body = self.replies.pop(0)
        if isinstance(body, Exception):
            raise body
        response = requests.Response()
        response.request = request
        response.status_code = status
        response.headers['X-Request-ID'] = 'synthetic-request'
        response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return response

    def close(self):
        pass


class RouterLifecycleTests(unittest.TestCase):
    def setUp(self):
        session = requests.Session()
        self.addCleanup(session.close)
        self.wire = Wire()
        for scheme in ('https://', 'http://'):
            session.mount(scheme, self.wire)
        self.router = VirtualRouter(api_endpoint=ROOT, username='user', password='synthetic',
                                    session=session, login_method='basic', retry_attempts=3)

    def check_request(self, method, url, body=None):
        request = self.wire.calls[-1]
        self.assertEqual((request.method, request.url), (method, url))
        if body is None:
            self.assertIsNone(request.body)
        else:
            self.assertEqual(request.headers['Content-Type'], 'application/json')
            self.assertEqual(json.loads(request.body), body)

    def test_packages_keeps_slot_metadata_and_objects(self):
        catalogue = {'meta': {'total_count': 1}, 'objects': [{'subscriptions': [
            {'amount': 2, 'used_quantity': 2, 'available_quantity': 0}]}]}
        self.wire.replies.append((200, catalogue))
        self.assertEqual(self.router.packages(otp='012345'), catalogue)
        self.check_request('GET', ROUTERS + 'packages/')
        self.assertEqual(self.wire.calls[-1].headers['OTP'], '012345')

    def test_router_entitlement_reads(self):
        for method, path in ((self.router.resource_profile, 'resource-profile/'),
                             (self.router.service_capabilities, 'service-capabilities/')):
            payload = {'objects': [], 'limits': {'max': 5}}
            self.wire.replies.append((200, payload))
            self.assertEqual(method('router-1'), payload)
            self.check_request('GET', ROUTER + path)

    def test_unavailable_capabilities_is_not_empty_entitlement(self):
        self.wire.replies.append((503, {'unavailable_reason': 'apply_pending'}))
        with self.assertRaises(errors.ServerError) as caught:
            self.router.service_capabilities('router-1', otp='123456')
        self.assertEqual(caught.exception.status_code, 503)
        self.assertIn('apply_pending', caught.exception.message)
        self.assertEqual(len(self.wire.calls), 1)

    def test_start_stop_empty_objects_and_async_acknowledgement(self):
        accepted = {'operation_uuid': OPERATION, 'objects': []}
        self.wire.replies.extend([(202, accepted), (202, b'')])
        self.assertEqual(self.router.start('router-1', otp='654321'), accepted)
        self.check_request('POST', ROUTER + 'action/?do=start', {})
        self.assertEqual(self.wire.calls[-1].headers['OTP'], '654321')
        self.assertIsNone(self.router.stop('router-1'))
        self.check_request('POST', ROUTER + 'action/?do=stop', {})
        self.assertEqual(len(self.wire.calls), 2)

    def test_delete_accepted_or_completed(self):
        for status in (202, 204):
            self.wire.replies.append((status, b''))
            self.assertIsNone(self.router.delete('router-1'))
            self.check_request('DELETE', ROUTER)
            self.assertEqual(self.router.c.resp.status_code, status)

    def test_binding_uses_only_subscription_and_workflow_revision(self):
        self.wire.replies.append((202, {'request_uuid': REQUEST}))
        result = self.router.bind_subscription('router-1', 1234, expected_workflow_revision=7)
        self.assertEqual(result, {'request_uuid': REQUEST})
        self.check_request('POST', ROUTER + 'action/?do=bind_subscription',
                           {'subscription_id': 1234, 'expected_workflow_revision': 7})
        with self.assertRaises(TypeError):
            self.router.bind_subscription('router-1', 1234, desired_configuration_version=7)
        for subscription, revision in ((True, 7), (1234, False), (1234, '7')):
            with self.assertRaises(ValueError):
                self.router.bind_subscription('router-1', subscription,
                                              expected_workflow_revision=revision)
        self.assertEqual(len(self.wire.calls), 1)

    def test_binding_conflict_preserves_server_diagnostics(self):
        self.wire.replies.append((409, {'field': 'expected_workflow_revision'}))
        with self.assertRaises(errors.ClientError) as caught:
            self.router.bind_subscription('router-1', 1234, expected_workflow_revision=7)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.request_id, 'synthetic-request')
        self.assertIn('expected_workflow_revision', caught.exception.message)
        self.assertEqual(len(self.wire.calls), 1)

    def test_ha_status_and_reconcile_keep_exact_ids(self):
        disabled = {'enabled': False}
        blocked = {'operation': {'operation_uuid': OPERATION}, 'state': 'blocked'}
        accepted = {'objects': [], 'request_uuid': REQUEST, 'operation_uuid': OPERATION}
        self.wire.replies.extend([(200, disabled), (200, blocked), (202, accepted)])
        self.assertEqual(self.router.ha_status('router-1'), disabled)
        self.check_request('GET', ROUTER + 'ha/')
        operation = self.router.ha_status('router-1')['operation']['operation_uuid']
        result = self.router.reconcile_ha('router-1', operation_uuid=operation,
                                          request_uuid=REQUEST, otp='123456')
        self.assertEqual(result, accepted)
        self.check_request('POST', ROUTER + 'ha/', {'action': 'reconcile',
                           'request_uuid': REQUEST, 'operation_uuid': OPERATION})
        self.assertEqual(self.wire.calls[-1].headers['OTP'], '123456')

    def test_invalid_identifiers_never_leave_the_process(self):
        for router in (None, '', '..', 'a/b', 'a?do=start', '%2e%2e'):
            with self.assertRaises(ValueError):
                self.router.stop(router)
        for request, operation in ((None, OPERATION), (REQUEST, '')):
            with self.assertRaises(ValueError):
                self.router.reconcile_ha('router-1', request_uuid=request, operation_uuid=operation)
        self.assertFalse(self.wire.calls)

    def test_ambiguous_writes_are_not_replayed(self):
        self.wire.replies.extend([(503, {'error': 'busy'}), (None, requests.ReadTimeout())])
        with self.assertRaises(errors.ServerError):
            self.router.start('router-1')
        with self.assertRaises(requests.ReadTimeout):
            self.router.reconcile_ha('router-1', request_uuid=REQUEST, operation_uuid=OPERATION)
        self.assertEqual(len(self.wire.calls), 2)

    def test_edit_full_configuration_without_mutating_snapshot(self):
        saved = {'name': 'old', 'routes': [], 'vpn': {'active': False},
                 'lan_interface': [{'uuid': 'second', 'order': 1}, {'uuid': 'first', 'order': 2}],
                 'nat': {'address_forwarding': []}, 'services': {'other': {'setting': ''}}}
        snapshot = {'uuid': 'router-1', 'configuration': saved, 'type': 'basic',
                    'desired_configuration_version': 6, 'applied_configuration_version': 5,
                    'state': 'started', 'status': 'busy', 'owner': 'other', 'jobs': [1],
                    'registration_status': 'registered', 'config_status': 'pending',
                    'config_error': 'error', 'workflow_revision': 23}
        self.wire.replies.extend([(200, {'objects': [snapshot]}), (202, b'')])
        current = self.router.get('router-1')
        self.check_request('GET', ROUTER)
        body = self.router.prepare_update(current)
        body['configuration']['name'] = 'new'
        body['configuration']['lan_interface'][0]['name'] = 'edited'
        self.assertEqual(current, snapshot)
        expected = deepcopy(saved)
        expected['name'] = 'new'
        expected['lan_interface'][0]['name'] = 'edited'
        self.assertIsNone(self.router.update('router-1', body))
        self.check_request('PUT', ROUTER, {'type': 'basic', 'configuration': expected,
                                           'desired_configuration_version': 6})
        self.assertEqual(len(self.wire.calls), 2)

    def test_omit_unchanged_secrets_without_dropping_identity(self):
        saved = {'openvpn_users': [{'uuid': 'user', 'password': ''}],
                 'vpn': {'tunnels': [{'uuid': 'tunnel', 'pre_shared_key': 'masked'}]},
                 'services': {'wireguard': {'servers': [{'name': 'office', 'private_key': None}],
                                            'peers': [{'public_key': 'key', 'preshared_key': ''}]}}}
        body = self.router.prepare_update({'type': 'basic', 'configuration': saved,
                                           'desired_configuration_version': 0})
        self.assertEqual(body['configuration'], {
            'openvpn_users': [{'uuid': 'user'}], 'vpn': {'tunnels': [{'uuid': 'tunnel'}]},
            'services': {'wireguard': {'servers': [{'name': 'office'}],
                                       'peers': [{'public_key': 'key'}]}}})
        self.assertEqual(body['desired_configuration_version'], 0)

    def test_missing_or_invalid_guard_does_not_fall_back_to_workflow_revision(self):
        router = {'type': 'basic', 'configuration': {'name': 'old'}, 'workflow_revision': 7}
        for invalid in (router, {}, None, *[dict(router, desired_configuration_version=value)
                                          for value in (None, '1', True, -1, 1.0)]):
            with self.assertRaises(ValueError):
                self.router.prepare_update(invalid)
        self.assertFalse(self.wire.calls)

    def test_stale_save_is_returned_to_caller_without_refresh_or_replay(self):
        body = self.router.prepare_update({'type': 'basic', 'configuration': {'name': 'old'},
                                           'desired_configuration_version': 1})
        self.wire.replies.append((409, {'code': 'STALE_CONFIG_VERSION'}))
        with self.assertRaises(errors.ClientError) as caught:
            self.router.update('router-1', body)
        self.assertIn('STALE_CONFIG_VERSION', caught.exception.message)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(len(self.wire.calls), 1)
        self.check_request('PUT', ROUTER, body)
