"""Observe prepared requests at the adapter, without contacting a provider."""
import base64
from pathlib import Path
import tempfile
import threading
from unittest import TestCase, mock

import requests

from cloudsigma.conf import config
from cloudsigma.generic import GenericClient
from cloudsigma.resource import Drive
from cloudsigma.resumable_upload import Upload, UploadError


ROOT = 'https://fixture.invalid/api/2.0/'
PAIR = {'username': 'configured', 'password': 'synthetic'}


def response(status, body=b'{}'):
    result = requests.Response()
    result.status_code = status
    result._content = body
    if status in (307, 308):
        result.headers['Location'] = ROOT + 'moved/'
    return result


class UploadDispatchTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.image = Path(directory.name) / 'image.raw'
        self.image.write_bytes(b'\xffabc')
        self.send = self.start_patch(mock.patch.object(
            requests.adapters.HTTPAdapter, 'send', autospec=True))
        self.netrc = self.start_patch(mock.patch(
            'requests.sessions.get_netrc_auth', return_value=('ambient', 'fixture')))
        self.environment = self.start_patch(mock.patch(
            'requests.sessions.get_environ_proxies', return_value={'https': 'http://ambient.invalid'}))

    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def uploader(self, options, **kwargs):
        upload = Upload(self.image, generic_client_kwargs={'api_endpoint': ROOT, **options},
                        n_threads=1, retry_delay=0, **kwargs)
        self.addCleanup(upload.c.http.close)
        self.addCleanup(upload.dc.c.http.close)
        return upload

    def replies(self, *items):
        pending = iter(items)

        def send(adapter, request, **kwargs):
            item = next(pending)
            if isinstance(item, Exception):
                raise item
            item.request = request
            item.url = request.url
            return item

        self.send.reset_mock()
        self.send.side_effect = send

    def dispatched(self, methods):
        calls = self.send.call_args_list
        self.assertEqual([c.args[1].method for c in calls], methods)
        for call in calls:
            self.assertEqual(call.args[0].max_retries.total, 0)
        self.netrc.assert_not_called()
        self.environment.assert_not_called()
        return [c.args[1] for c in calls]

    def test_none_never_uses_configured_or_ambient_credentials(self):
        for configured in ({}, PAIR, {**PAIR, 'login_method': 'session', 'secret': 'synthetic'}):
            with self.subTest(keys=list(configured)), mock.patch.dict(config, configured, clear=True):
                self.replies(response(201, b'{"uuid":"drive"}'),
                             response(200, b'{"size":4}'), response(404), response(201))
                self.uploader({'login_method': 'none'}).upload()
                for request in self.dispatched(['POST', 'GET', 'GET', 'POST']):
                    for name in ('Authorization', 'Cookie', 'OTP', 'Proxy-Authorization'):
                        self.assertNotIn(name, request.headers)

    def test_configured_none_needs_no_credentials(self):
        with mock.patch.dict(config, {'login_method': 'none'}, clear=True):
            self.replies(response(404), response(201))
            self.uploader({}, drive_uuid='drive').upload_chunk(1, 0, 4)
            for request in self.dispatched(['GET', 'POST']):
                self.assertNotIn('Authorization', request.headers)

    def test_basic_config_and_explicit_precedence_with_proxy(self):
        proxy = {'https': 'http://explicit.invalid'}
        for options, pair in (({}, b'configured:synthetic'),
                              ({'username': 'explicit', 'password': 'value'}, b'explicit:value')):
            with self.subTest(options=list(options)), mock.patch.dict(config, PAIR, clear=True):
                self.replies(response(404), response(201))
                self.uploader(dict(options, proxies=proxy), drive_uuid='drive').upload_chunk(1, 0, 4)
                for request in self.dispatched(['GET', 'POST']):
                    self.assertEqual(request.headers['Authorization'],
                                     'Basic ' + base64.b64encode(pair).decode('ascii'))
                for call in self.send.call_args_list:
                    self.assertEqual(call.kwargs['proxies'], proxy)

    def test_missing_basic_credentials_never_dispatch(self):
        with mock.patch.dict(config, {}, clear=True), self.assertRaisesRegex(ValueError, 'username and password'):
            self.uploader({'login_method': 'basic'})
        self.dispatched([])

    def test_session_digest_and_unknown_rejected_before_client_or_otp(self):
        with mock.patch.object(GenericClient, '_session_otp') as otp:
            for mode in ('session', 'digest', 'unknown'):
                with self.subTest(mode=mode), mock.patch.dict(config, {**PAIR, 'secret': 'synthetic',
                                                                      'login_method': mode}):
                    for options in ({}, {'login_method': mode}):
                        with self.assertRaisesRegex(ValueError, 'basic or none'):
                            self.uploader(options)
            otp.assert_not_called()
        self.dispatched([])

    def test_borrowed_session_environment_and_custom_client_rejected(self):
        with requests.Session() as session:
            session.auth = ('borrowed', 'synthetic')
            for options in ({'session': session}, {'trust_env': True}):
                with self.assertRaisesRegex(ValueError, 'SDK-owned'):
                    self.uploader(dict(options, login_method='none'))
            self.assertTrue(session.trust_env)
        with mock.patch.dict(config, {'client': 'custom:Client'}), self.assertRaisesRegex(ValueError, 'default client'):
            self.uploader(PAIR)
        self.dispatched([])

    def test_pre_cancelled_or_expired_before_initialization(self):
        cancelled = threading.Event()
        cancelled.set()
        with mock.patch.object(GenericClient, '__init__', return_value=None) as init, \
                mock.patch.object(GenericClient, '_session_otp') as otp:
            for mode in ('session', 'basic', 'none'):
                options = dict(PAIR, secret='synthetic', login_method=mode)
                with self.assertRaisesRegex(UploadError, 'cancelled'):
                    self.uploader(options, cancel_event=cancelled)
                with self.assertRaisesRegex(UploadError, 'deadline'):
                    self.uploader(options, deadline=0)
            init.assert_not_called()
            otp.assert_not_called()
        self.dispatched([])

    def test_cancelled_or_expired_before_provisioning(self):
        for reason in ('cancelled', 'deadline'):
            upload = self.uploader(PAIR)
            if reason == 'cancelled':
                upload.cancel_event.set()
            else:
                upload.deadline = 0
            with self.assertRaisesRegex(UploadError, reason):
                upload.upload()
            with self.assertRaisesRegex(UploadError, reason):
                _ = upload.remote_size
        self.dispatched([])

    def test_resumable_redirect_never_replays_post(self):
        for status in (307, 308):
            with self.subTest(status=status):
                self.replies(response(404), response(status))
                with self.assertRaisesRegex(UploadError, str(status)):
                    self.uploader(PAIR, drive_uuid='drive').upload_chunk(1, 0, 4)
                self.dispatched(['GET', 'POST'])

    def test_resumable_uncertain_send_only_reprobes(self):
        for failure in (requests.Timeout(), requests.ConnectionError()):
            with self.subTest(failure=type(failure)):
                self.replies(response(404), failure, response(404))
                with self.assertRaisesRegex(UploadError, 'uncertain'):
                    self.uploader(PAIR, drive_uuid='drive').upload_chunk(1, 0, 4)
                self.dispatched(['GET', 'POST', 'GET'])

    def test_legacy_link_redirect_returns_once_without_auth_or_environment(self):
        with requests.Session() as session:
            session.auth = ('borrowed', 'synthetic')
            session.cookies.set('sid', 'synthetic')
            session.headers['OTP'] = '123456'
            session.mount('https://', requests.adapters.HTTPAdapter(max_retries=3))
            drive = Drive(api_endpoint=ROOT, **PAIR, timeout=5, session=session, trust_env=True)
            for status in (307, 308):
                with self.subTest(status=status):
                    redirect = response(status)
                    self.replies(redirect, response(201))
                    result = drive.upload_chunk('/chunk/', self.image, 0, 4)
                    self.assertIs(result, redirect)
                    request, = self.dispatched(['POST'])
                    self.assertEqual(request.url, ROOT + 'chunk/')
                    self.assertEqual(request.body, b'\xffabc')
                    self.assertEqual(self.send.call_args.kwargs['timeout'], 5)
                    self.assertFalse(self.send.call_args.kwargs['proxies'])
                    for name in ('Authorization', 'Cookie', 'OTP', 'Proxy-Authorization'):
                        self.assertNotIn(name, request.headers)

    def test_legacy_uncertain_send_never_retries(self):
        drive = Drive(api_endpoint=ROOT, **PAIR, timeout=(2, 7), retry_attempts=3)
        self.addCleanup(drive.c.http.close)
        for failure in (requests.Timeout(), requests.ConnectionError()):
            with self.subTest(failure=type(failure)):
                self.replies(failure, response(201))
                with self.assertRaises(type(failure)) as raised:
                    drive.upload_chunk('/chunk/', self.image, 0, 4)
                self.assertIs(raised.exception, failure)
                self.dispatched(['POST'])
                self.assertEqual(self.send.call_args.kwargs['timeout'], (2, 7))
