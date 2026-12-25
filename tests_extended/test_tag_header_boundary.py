"""Strict tag response boundary, exercised through the production parser."""
import io
import unittest

from ci import run_live_lifecycle as lifecycle


class Source:
    def __init__(self, data):
        self.data = io.BytesIO(data)

    def makefile(self, mode):
        return self.data

    def settimeout(self, timeout):
        pass

    def sendall(self, data):
        pass


class TagHeaderBoundaryTests(unittest.TestCase):
    def parse(self, ending, *, status=200, headers=b'X-API-Version: t\r\n', body=b''):
        wire = (f'HTTP/1.1 {status} fixture\r\n'.encode() + headers + ending + body)
        conn = lifecycle._TagHTTPConnection('fixture.invalid')
        conn.sock = Source(wire)
        conn.request('GET', '/', preload_content=False, decode_content=False)
        return conn.getresponse()

    def test_exact_production_connection_accepts_both_controls(self):
        for status, headers, body in (
            (200, b'Content-Length: 2\r\nX-API-Version: t\r\n', b'{}'),
            (200, b'Transfer-Encoding: chunked\r\nX-API-Version: t\r\n', b'2\r\n{}\r\n0\r\n\r\n'),
        ):
            response = self.parse(b'\r\n', status=status, headers=headers, body=body)
            self.assertEqual(response.status, status)
            self.assertFalse(response._original_response.msg.defects)
            response.close()

    def test_interim_response_header_boundaries_are_also_strict(self):
        valid = (b'HTTP/1.1 100 Continue\r\nX-Test: yes\r\n\r\n'
                 b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}')
        conn = lifecycle._TagHTTPConnection('fixture.invalid')
        conn.sock = Source(valid)
        conn.request('GET', '/', preload_content=False, decode_content=False)
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        response.close()
        for ending in (b'\n', b'\r', b''):
            wire = b'HTTP/1.1 100 Continue\r\nX-Test: yes\r\n' + ending
            wire += b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}'
            conn = lifecycle._TagHTTPConnection('fixture.invalid')
            conn.sock = Source(wire)
            conn.request('GET', '/', preload_content=False, decode_content=False)
            with self.assertRaises(Exception):
                conn.getresponse()

    def test_exact_production_connection_refuses_all_invalid_boundary_roster(self):
        cases = []
        for status in (204, 404):
            headers = b'Content-Length: 0\r\nX-API-Version: t\r\n'
            for ending in (b'', b'\r', b'\n'):
                cases.append((status, headers, ending))
        for ending in (b'', b'\r', b'\n'):
            cases.append((204, b'X-API-Version: t\r\n', ending))
        for ending in (b'', b'\r', b'\n'):
            cases.append((200, b'Transfer-Encoding: chunked\r\nX-API-Version: t\r\n', ending))
        self.assertEqual(len(cases), 12)
        for case in cases:
            with self.subTest(case=case[:3]):
                args = case if len(case) == 4 else (*case, b'')
                with self.assertRaises(Exception):
                    self.parse(args[2], status=args[0], headers=args[1], body=args[3])

    def test_tag_adapter_installs_scoped_connection_class(self):
        proof = lifecycle._TagProof({'username': 'fixture', 'password': 'fixture'})
        session = proof.session()
        try:
            adapter = session.get_adapter('https://fixture.invalid/')
            pool = adapter.poolmanager.connection_from_url('https://fixture.invalid/')
            self.assertIs(pool.ConnectionCls, lifecycle._TagHTTPConnection)
            self.assertEqual(adapter.max_retries.total, 0)
            connection = pool._new_conn()
            self.assertIsInstance(connection, lifecycle._TagHTTPConnection)
            import ssl
            self.assertEqual(connection.cert_reqs, ssl.CERT_REQUIRED)
        finally:
            session.close()
