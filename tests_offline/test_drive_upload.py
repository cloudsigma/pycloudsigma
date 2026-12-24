import io
import unittest
from unittest.mock import Mock, patch

from requests.adapters import HTTPAdapter
from urllib3.response import HTTPResponse

from cloudsigma.drive_upload import DriveUpload, DriveUploadError, DriveUploadStatusError


UUID = b'12345678-9abc-def0-1234-56789abcdef0'


class TestDriveUpload(unittest.TestCase):
    def setUp(self):
        self.client = DriveUpload(location='zrh', username='u', password='p')
        self.pool = Mock()
        self.pool.urlopen.side_effect = self.receive
        connection = patch.object(HTTPAdapter, 'get_connection_with_tls_context',
                                  return_value=self.pool)
        self.connect = connection.start()
        self.addCleanup(connection.stop)
        self.sent = bytearray()
        self.status = 201
        self.result = UUID.upper() + b'\n'
        self.headers = {}

    def receive(self, **kwargs):
        while data := kwargs['body'].read(100000):
            self.sent.extend(data)
        self.reply = HTTPResponse(body=io.BytesIO(self.result), status=self.status,
                                  headers=self.headers, preload_content=False)
        return self.reply

    def test_wire_and_position(self):
        image = io.BytesIO(b'skip\x00\xff\r\n')
        image.seek(4)
        self.assertEqual(self.client.upload(image, timeout=30), UUID.decode())
        self.assertEqual(self.sent, b'\x00\xff\r\n')
        self.assertFalse(image.closed)
        request, verify = self.connect.call_args.args
        self.assertEqual(request.url, 'https://direct.zrh.cloudsigma.com/api/2.0/drives/upload/')
        self.assertIs(verify, True)
        self.assertEqual(self.connect.call_args.kwargs['proxies'], {})
        self.assertEqual(self.pool.cert_reqs, 'CERT_REQUIRED')
        wire = self.pool.urlopen.call_args.kwargs
        self.assertEqual(wire['method'], 'POST')
        self.assertEqual(wire['headers']['Authorization'], 'Basic dTpw')
        self.assertNotIn('Cookie', wire['headers'])
        self.assertEqual(wire['headers']['Content-Type'], 'application/octet-stream')
        self.assertEqual(wire['headers']['Content-Length'], '4')
        self.assertNotIn('Transfer-Encoding', wire['headers'])
        self.assertFalse(wire['chunked'])
        self.assertFalse(wire['redirect'])
        self.assertFalse(wire['preload_content'])
        self.assertEqual(wire['retries'].total, 0)
        self.assertTrue(0 < wire['timeout'].read_timeout <= 30)
        self.assertTrue(self.reply.closed)

    def test_bounded_short_reads(self):
        reads = []

        class Short(io.BytesIO):
            def read(self, n=-1):
                reads.append(n)
                return super().read(min(n, 8192))

        data = bytes(range(256)) * 1024
        self.client.upload(Short(data), timeout=1)
        self.assertEqual(self.sent, data)
        self.assertTrue(all(0 <= n <= 65536 for n in reads))

    def test_untrusted_location_or_credentials(self):
        for name in ('evil.org', 'zrh@evil', 'zrh/', 'a\n', '-foo', 'https://zrh', 'x' * 64):
            with self.assertRaises(ValueError):
                DriveUpload(location=name, username='u', password='p')
        for user, password in [('a:b', 'p'), ('u', '\n'), ('u', ''), ('u', '☃')]:
            with self.assertRaises(ValueError):
                DriveUpload(location='zrh', username=user, password=password)
        self.connect.assert_not_called()

    def test_invalid_source_or_timeout_before_dispatch(self):
        past = io.BytesIO(b'x')
        past.seek(3)
        for image in (io.StringIO('text'), io.BytesIO(), past, object()):
            with self.assertRaises(ValueError):
                self.client.upload(image, timeout=2)
        for timeout in (0, -1, True, 3601, float('nan'), float('inf'), None):
            with self.assertRaises(ValueError):
                self.client.upload(io.BytesIO(b'x'), timeout=timeout)
        self.connect.assert_not_called()

    def test_no_status_replay(self):
        self.headers['Location'] = 'https://elsewhere.invalid/secret'
        for self.status in (301, 302, 303, 307, 308, 401, 429, 503):
            self.pool.urlopen.reset_mock()
            with self.assertRaises(DriveUploadStatusError) as error:
                self.client.upload(io.BytesIO(b'x'), timeout=1)
            self.assertEqual(error.exception.status, self.status)
            self.assertNotIn('secret', str(error.exception))
            self.assertTrue(self.reply.closed)
            self.pool.urlopen.assert_called_once()

    def test_interruption_sanitized_without_retry(self):
        def interrupt(**kwargs):
            self.sent.extend(kwargs['body'].read(2))
            raise OSError('secret')

        self.pool.urlopen.side_effect = interrupt
        with self.assertRaises(DriveUploadError) as error:
            self.client.upload(io.BytesIO(b'abcdef'), timeout=1)
        self.assertEqual(self.sent, b'ab')
        self.assertNotIn('secret', str(error.exception))
        self.assertIsNone(error.exception.__context__)
        self.pool.urlopen.assert_called_once()

    def test_premature_eof_and_oversized_read(self):
        for value in (b'', b'long', 'x'):
            class Broken(io.BytesIO):
                def read(self, n=-1):
                    return value if n else b''

            with self.assertRaises(DriveUploadError):
                self.client.upload(Broken(b'x'), timeout=1)
            self.assertFalse(self.sent)

    def test_deadline_during_read(self):
        with patch('cloudsigma.drive_upload.time.monotonic', side_effect=[0, 0, 0, 2]):
            with self.assertRaisesRegex(DriveUploadError, 'timeout'):
                self.client.upload(io.BytesIO(b'abc'), timeout=1)
        self.assertFalse(self.sent)
        self.pool.urlopen.assert_called_once()

    def test_bounded_plain_uuid_only(self):
        for self.result in (b'', UUID + b'secret', b'"' + UUID + b'"', UUID + b' ' * 1000, b'\xff'):
            with self.assertRaises(DriveUploadError) as error:
                self.client.upload(io.BytesIO(b'x'), timeout=1)
            self.assertNotIn('secret', str(error.exception))
            self.assertTrue(self.reply.closed)
        self.headers['Content-Encoding'] = 'gzip'
        self.result = UUID
        with self.assertRaises(DriveUploadError):
            self.client.upload(io.BytesIO(b'x'), timeout=1)
