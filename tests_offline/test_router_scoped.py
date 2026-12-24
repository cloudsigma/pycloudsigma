"""Exercise real request serialization without contacting a router."""
import json
import unittest
from unittest.mock import patch

import requests

from cloudsigma import errors
from cloudsigma.virtual_router import VirtualRouter


ROOT = 'https://fixture.invalid/api/2.0/'
URL = ROOT + 'virtual_routers/router-1/'
ID = 'dab555d4-8e94-4d35-a57a-ba3402d4f7c1'
HOST = {'name': 'app-host', 'kind': 'host', 'value': '192.168.10.20'}
VERSION = {'desired_configuration_version': 7}


class ScopedActions(unittest.TestCase):
    def setUp(self):
        session = requests.Session()
        self.addCleanup(session.close)
        self.router = VirtualRouter(api_endpoint=ROOT, username='owner', password='synthetic',
                                    session=session, login_method='basic', retry_attempts=3)
        mock = patch.object(session, 'send')
        self.send = mock.start()
        self.addCleanup(mock.stop)
        self.reply = {'objects': [{'uuid': ID}], 'meta': {'total_count': 1}, 'operation': 'op1'}
        self.respond(200, self.reply)

    def respond(self, status, body):
        response = requests.Response()
        response.status_code = status
        response.headers['X-Request-ID'] = 'request-1'
        response._content = json.dumps(body).encode() if body is not None else b''
        self.send.return_value = response

    def check(self, verb, suffix, body=None):
        self.send.assert_called_once()
        request = self.send.call_args.args[0]
        self.assertEqual((request.method, request.url), (verb, URL + suffix))
        self.assertEqual(request.headers['OTP'], '012345')
        if body is None:
            self.assertIsNone(request.body)
        else:
            self.assertEqual(request.headers['Content-Type'], 'application/json')
            self.assertEqual(json.loads(request.body), body)
        self.send.reset_mock()

    def post(self, action, expected, *args, **kwargs):
        result = getattr(self.router, action)('router-1', *args, otp='012345', **kwargs)
        self.assertEqual(result, self.reply)
        self.check('POST', 'action/?do=' + action, expected)

    def test_scoped_reads_preserve_metadata(self):
        for method, suffix in [('list_backups', 'backups/'), ('policy_objects', 'policy-objects/'),
                               ('routing_status', 'routing/status/'),
                               ('application_catalogue', 'application-catalogue/'),
                               ('domain_filtering_report', 'domain-filtering/report/')]:
            with self.subTest(method=method):
                self.assertEqual(getattr(self.router, method)('router-1', otp='012345'), self.reply)
                self.check('GET', suffix)

    def test_backup_creation(self):
        self.post('create_backup', {'name': 'before', 'request_id': ID, **VERSION},
                  'before', request_id=ID, **VERSION)

    def test_restore_keeps_safety_backup(self):
        self.reply['safety_backup_uuid'] = '1c63ec93-180c-4284-adbe-35dfdf841b7c'
        self.respond(202, self.reply)
        self.post('restore_backup', {'backup_uuid': ID, **VERSION}, ID, **VERSION)

    def test_delete_backup_only_sends_identity(self):
        self.reply = None
        self.respond(204, None)
        self.post('delete_backup', {'backup_uuid': ID}, ID)

    def test_policy_operations(self):
        for operation, fields in [('create', {'object': HOST}),
                                  ('replace', {'object_uuid': ID, 'object': HOST}),
                                  ('clone', {'object_uuid': ID, 'name': 'app-copy'}),
                                  ('import', {'catalogue': {'objects': [dict(HOST, uuid=ID)]}}),
                                  ('delete', {'object_uuids': [ID]}), ('bindings', {'bindings': []})]:
            with self.subTest(operation=operation):
                self.post('edit_policy_objects', {'operation': operation, **VERSION, **fields},
                          operation, **VERSION, **fields)

    def test_policy_rejects_mixed_missing_and_unissued_fields(self):
        for operation, fields in [('create', {'object': dict(HOST, uuid=ID)}),
                                  ('replace', {'object': HOST}), ('drop', {}),
                                  ('delete', {'object_uuids': ID}), ('bindings', {}),
                                  ('clone', {'object_uuid': ID, 'name': 'copy', 'object': HOST})]:
            with self.assertRaises(ValueError):
                self.router.edit_policy_objects('router-1', operation, **VERSION, **fields)
        self.send.assert_not_called()

    def test_guard_invalid_versions_and_ids(self):
        for version in [None, False, -1, '7']:
            with self.assertRaises(ValueError):
                self.router.restore_backup('router-1', ID, desired_configuration_version=version)
        with self.assertRaises(ValueError):
            self.router.create_backup('router-1', 'save', request_id='invalid', **VERSION)
        with self.assertRaises(ValueError):
            self.router.routing_status('../other')
        self.send.assert_not_called()

    def test_conflicts_never_refresh_or_replay(self):
        self.respond(409, {'code': 'STALE_CONFIG_VERSION'})
        for method, args, fields in [('create_backup', ['before'], {'request_id': ID}),
                                     ('restore_backup', [ID], {}),
                                     ('edit_policy_objects', ['create'], {'object': HOST})]:
            with self.assertRaises(errors.ClientError) as caught:
                getattr(self.router, method)('router-1', *args, **VERSION, **fields)
            self.assertEqual(caught.exception.status_code, 409)
            self.assertIn('STALE_CONFIG_VERSION', caught.exception.message)
            self.send.assert_called_once()
            self.send.reset_mock()

    def test_nat_scoped_fields_not_aggregate(self):
        addresses = {'external_address': '203.0.113.11', 'target_address': '192.168.10.10'}
        self.post('add_nat_address_forward', {'name': 'web-host', **addresses}, 'web-host', **addresses)
        self.post('remove_nat_address_forward', {'name': 'web-host'}, 'web-host')

    def test_openvpn_password_only_in_add_body(self):
        self.post('add_openvpn_user', {'username': 'alice', 'password': 'synthetic-only'},
                  'alice', password='synthetic-only')
        self.post('remove_openvpn_user', {'username': 'alice'}, 'alice')

    def test_password_not_echoed_on_failure(self):
        self.respond(503, {'error': 'synthetic-only'})
        with self.assertRaises(errors.ServerError) as caught:
            self.router.add_openvpn_user('router-1', 'alice', password='synthetic-only')
        self.assertNotIn('synthetic-only', repr(caught.exception))
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(caught.exception.request_id, 'request-1')
        self.send.assert_called_once()

    def test_invalid_user_input_not_sent(self):
        for name, password in [('alice', 'short'), ('alice', 'a' * 257), ('1abc', 'a' * 12)]:
            with self.assertRaises(ValueError):
                self.router.add_openvpn_user('router-1', name, password=password)
        self.send.assert_not_called()

    def test_ambiguous_write_not_retried(self):
        self.send.side_effect = requests.ReadTimeout()
        with self.assertRaises(requests.ReadTimeout):
            self.router.remove_nat_address_forward('router-1', 'web-host')
        self.send.assert_called_once()
