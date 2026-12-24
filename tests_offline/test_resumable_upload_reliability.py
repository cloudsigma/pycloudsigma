import threading
import tempfile
from pathlib import Path
from unittest import TestCase, mock

import requests

from cloudsigma.resumable_upload import Upload, UploadError
from cloudsigma.upload_client import CSUploader


class ResumableUploadReliabilityTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'image.raw'
        self.path.write_bytes(b'payload')

    def make_upload(self, **kwargs):
        upload = Upload(str(self.path), drive_uuid='drive', chunk_size=4,
                        generic_client_kwargs={
                            'api_endpoint': 'https://api.example/',
                            'username': 'u', 'password': 'p',
                            'login_method': 'basic'}, **kwargs)
        self.addCleanup(upload.c._session.close)
        self.addCleanup(upload.dc.c._session.close)
        return upload

    def test_permanent_worker_failure_stops_without_requeue(self):
        upload = self.make_upload(max_attempts=3, progress_report_interval=0.001)
        calls = []

        def fail(*args):
            calls.append(args)
            raise ValueError('permanent')

        upload.upload_chunk = fail
        upload._drive_size = upload.file_size
        with self.assertRaisesRegex(ValueError, "permanent"):
            upload.upload()
        self.assertTrue(upload._workers)
        self.assertIsInstance(upload._worker_error, ValueError)
        self.assertEqual(len(calls), 1)
        self.assertTrue(upload.queue.empty())
        self.assertTrue(all(not worker.is_alive() for worker in upload._workers))

    def test_request_timeout_redirect_protection_and_body_redaction(self):
        upload = self.make_upload()
        calls = []

        class Response:
            status_code = 400
            text = 'sensitive server body'

        def get(session, url, **kwargs):
            calls.append(('get', kwargs))
            return type('Probe', (), {'status_code': 404})()

        def post(session, url, **kwargs):
            calls.append(('post', kwargs))
            return Response()

        with mock.patch('requests.Session.get', get), mock.patch('requests.Session.post', post):
            with self.assertRaises(Exception) as caught:
                upload.upload_chunk(1, 0, 4)
        self.assertEqual([c[0] for c in calls], ['get', 'post'])
        self.assertNotIn('sensitive server body', str(caught.exception))
        self.assertTrue(all(call[1]['timeout'] == 30 for call in calls))
        self.assertTrue(all(call[1]['allow_redirects'] is False for call in calls))

    def test_ambiguous_post_is_probed_before_replay(self):
        upload = self.make_upload(max_attempts=2, retry_delay=0)
        calls = []
        probe_statuses = iter((404, 200))

        def get(session, url, **kwargs):
            calls.append('probe')
            return type('Response', (), {'status_code': next(probe_statuses)})()

        def post(session, url, **kwargs):
            calls.append('post')
            if calls.count('post') == 1:
                raise requests.Timeout('ambiguous')
            return type('Response', (), {'status_code': 201})()

        with mock.patch('requests.Session.get', get), mock.patch('requests.Session.post', post):
            upload.upload_chunk(1, 0, 4)
        self.assertEqual(calls, ['probe', 'post', 'probe'])

    def test_cancel_event_prevents_retry(self):
        upload = self.make_upload(max_attempts=3, retry_delay=0)
        upload.cancel_event.set()
        with self.assertRaisesRegex(UploadError, 'cancel'):
            upload.upload_chunk(1, 0, 4)


    def test_probe_error_never_posts(self):
        for code in (301, 307, 401, 403, 429, 500):
            with self.subTest(code=code), mock.patch.object(requests.Session, 'get') as get, mock.patch.object(requests.Session, 'post') as post:
                get.return_value.status_code = code
                with self.assertRaisesRegex(UploadError, str(code)):
                    self.make_upload().upload_chunk(1, 0, 4)
                get.assert_called_once()
                post.assert_not_called()

    def test_missing_after_timeout_is_not_replayed(self):
        with mock.patch.object(requests.Session, 'get') as get, mock.patch.object(requests.Session, 'post') as post:
            get.return_value.status_code = 404
            post.side_effect = requests.Timeout('secret')
            with self.assertRaisesRegex(UploadError, 'uncertain'):
                self.make_upload(retry_delay=0).upload_chunk(1, 0, 4)
            self.assertEqual(get.call_count, 2)
            self.assertEqual(get.call_args_list[0], get.call_args_list[1])
            post.assert_called_once()

    def test_exhausted_probes_are_bounded_and_redacted(self):
        with mock.patch.object(requests.Session, 'get', side_effect=requests.Timeout('secret')) as get:
            with self.assertRaisesRegex(UploadError, '3 attempts') as caught:
                self.make_upload(retry_delay=0).upload_chunk(1, 0, 4)
            self.assertNotIn('secret', str(caught.exception))
            self.assertEqual(get.call_count, 3)

    def test_timeout_recomputed_between_probe_and_post(self):
        with mock.patch('cloudsigma.resumable_upload.time.monotonic', return_value=80):
            upload = self.make_upload(deadline=100)
        with mock.patch.object(requests.Session, 'get') as get, mock.patch.object(requests.Session, 'post') as post, \
                mock.patch('cloudsigma.resumable_upload.time.monotonic', side_effect=[90, 99]):
            get.return_value.status_code = 404
            post.return_value.status_code = 201
            upload.upload_chunk(1, 0, 4)
            self.assertEqual(get.call_args.kwargs['timeout'], 10)
            self.assertEqual(post.call_args.kwargs['timeout'], 1)

    def test_expired_before_creation_or_post(self):
        with mock.patch('cloudsigma.resumable_upload.time.monotonic', return_value=-1):
            upload = self.make_upload(deadline=0)
        upload.drive_uuid = None
        with mock.patch.object(upload, 'create') as create, self.assertRaisesRegex(UploadError, 'deadline'):
            upload.upload()
        create.assert_not_called()
        with mock.patch('cloudsigma.resumable_upload.time.monotonic', return_value=80):
            upload = self.make_upload(deadline=100)
        with mock.patch.object(requests.Session, 'get') as get, mock.patch.object(requests.Session, 'post') as post, \
                mock.patch('cloudsigma.resumable_upload.time.monotonic', side_effect=[90, 101]):
            get.return_value.status_code = 404
            with self.assertRaisesRegex(UploadError, 'deadline'):
                upload.upload_chunk(1, 0, 4)
            post.assert_not_called()

    def test_retry_rebuilds_queue_and_leaves_external_event_untouched(self):
        event = threading.Event()
        upload = self.make_upload(cancel_event=event, n_threads=1)
        upload._drive_size = upload.file_size
        upload.chunk_size = 2
        upload.upload_chunk = mock.Mock(side_effect=ValueError('stop'))
        with self.assertRaises(ValueError):
            upload.upload()
        self.assertFalse(event.is_set())
        upload.upload_chunk = mock.Mock()
        upload.retry()
        self.assertEqual(upload.upload_chunk.call_count, 3)
        self.assertEqual(upload.uploaded_size, upload.file_size)
        self.assertFalse(event.is_set())

    def test_legacy_worker_propagates_failure_without_requeue(self):
        uploader = CSUploader('https://example.invalid', str(self.path), 4, 'u', 'p', n_threads=1)
        uploader.init_upload = mock.Mock(return_value='drive')
        uploader.upload_chunk = mock.Mock(side_effect=OSError('failed send'))
        with self.assertRaisesRegex(OSError, 'failed send'):
            uploader.start()
        uploader.upload_chunk.assert_called_once()
        self.assertTrue(all(not worker.is_alive() for worker in uploader._workers))

    def test_legacy_timeout_and_cancellation(self):
        with mock.patch('urllib.request.OpenerDirector.open') as send:
            uploader = CSUploader('https://example.invalid', str(self.path), 4, 'u', 'p')
            uploader.opener.open('https://example.invalid')
            self.assertEqual(send.call_args.kwargs['timeout'], 30)
            uploader.opener.open('https://example.invalid', timeout=5)
            self.assertEqual(send.call_args.kwargs['timeout'], 5)
            uploader.cancel_event.set()
            with self.assertRaisesRegex(UploadError, 'cancel'):
                uploader.start()
            self.assertEqual(send.call_count, 2)
