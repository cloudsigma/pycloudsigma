"""Full synthetic tag lifecycle matrix through the production HTTPS adapter."""
import json
from pathlib import Path
import ssl
import sys
import unittest
from unittest.mock import patch

import requests
import urllib3

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_tag_contrast as contrast
from test_tag_headers import Peer, framed


class ProductionConnectionLifecycleTests(unittest.TestCase):
    def run_case(self, at, case):
        original = requests.adapters.HTTPAdapter.build_response
        attempted_statuses = []
        parser_results = []

        def build(adapter, request, fixture):
            if '/drives/' in request.url:
                return original(adapter, request, fixture)
            n = len(attempted_statuses) + 1
            attempted_statuses.append(fixture.status)
            fields = fixture.headers
            data = fixture._fp.getvalue()
            fields.add('Vary', 'Origin')
            fields.add('vArY', 'Accept-Encoding, Cookie')
            end = b'\r\n'
            if fixture.status in (200, 201) and case != 'short-length':
                del fields['Content-Length']
                fields['Transfer-Encoding'] = 'chunked'
                data = framed(data)
            if fixture.status == 204:
                fields['Content-Length'] = '0'
            if n == at:
                if case in ('eof', 'cr', 'lf', 'absent204-eof', 'absent204-cr', 'absent204-lf'):
                    end = {'eof': b'', 'cr': b'\r', 'lf': b'\n'}[case.removeprefix('absent204-')]
                if case.startswith('absent204-'):
                    del fields['Content-Length']
                if case == 'missing-proof':
                    del fields['X-Request-ID']
                if case == 'duplicate':
                    fields.add('x-api-version', fields['X-API-Version'])
                if case == 'missing-length':
                    del fields['Content-Length']
                if case == 'invalid-length':
                    fields['Content-Length'] = '00'
                if case == 'nonzero-length':
                    fields['Content-Length'] = '1'
                    data = b'x'
                if case == 'transfer':
                    del fields['Content-Length']
                    fields['Transfer-Encoding'] = 'chunked'
                    data = b'0\r\n\r\n'
                if case == 'mixed':
                    fields['Transfer-Encoding'] = 'chunked'
                    data = b'0\r\n\r\n'
                if case == 'short-length':
                    self.assertNotIn('Transfer-Encoding', fields)
                    self.assertEqual(fields['Content-Length'], str(len(data)))
                    data = data[:-1]
                if case == 'bad-chunk':
                    data = data[:4] + b'xx' + data[6:]
                if case == 'truncated-chunk':
                    data = data[:-2]
                if case == 'bad-end':
                    data = data[:-2] + b'xx'
            header_bytes = b''.join(f'{key}: {value}\r\n'.encode('ascii') for key, value in fields.items())
            if case == 'malformed-header' and n == at:
                header_bytes += b'BrokenHeader\r\n'
            wire = f'HTTP/1.1 {fixture.status} test\r\n'.encode('ascii') + header_bytes + end + data
            pool = adapter.poolmanager.connection_from_url(request.url)
            connection = pool._new_conn()
            self.assertIsInstance(connection, contrast.legacy._TagHTTPConnection)
            self.assertIsInstance(connection, urllib3.connection.HTTPSConnection)
            self.assertEqual(connection.cert_reqs, ssl.CERT_REQUIRED)
            connection.sock = Peer(wire)
            connection.request(request.method, '/', preload_content=False, decode_content=False)
            try:
                raw = connection.getresponse()
            except Exception as exc:
                parser_results.append(('error', type(exc).__name__))
                raise
            parser_results.append(('response', raw.status, tuple(raw._original_response.msg.defects)))
            return original(adapter, request, raw)

        with patch.object(requests.adapters.HTTPAdapter, 'build_response', build):
            code, output, provider = contrast.exercise()
        row = json.loads(output.splitlines()[-1])
        accepted = code == 0 and row['status'] == 'passed' and row['cleanup'].get('absence_confirmed') is True
        self.assertEqual(attempted_statuses[at - 1], {10: 204, 11: 404, 14: 200}[at])
        # The CLI converts transport errors to failed receipts. A broken fixture
        # (e.g. KeyError before getresponse) must never count as an expected refusal.
        self.assertEqual(len(attempted_statuses), len(provider.calls))
        self.assertEqual(len(parser_results), len(attempted_statuses))
        self.assertEqual(provider.calls.count('DELETE'), 1)
        self.assertEqual(provider.calls, contrast.SEQUENCE[:len(provider.calls)])
        self.assertLessEqual(len(provider.calls), len(contrast.SEQUENCE))
        if case in ('normal', 'absent204-normal'):
            self.assertTrue(accepted)
            self.assertEqual(provider.calls, contrast.SEQUENCE)
            self.assertTrue(all(result[0] == 'response' and not result[2]
                                for result in parser_results))
        else:
            self.assertFalse(accepted)
            self.assertEqual(code, 1)
            self.assertEqual(row['status'], 'failed')
            self.assertFalse(row['cleanup'].get('absence_confirmed'))
            self.assertNotIn('delete_and_confirm_absence', row['checks'])
            self.assertTrue(parser_results)
            if case in ('eof', 'cr', 'lf', 'absent204-eof', 'absent204-cr', 'absent204-lf',
                        'malformed-header'):
                self.assertEqual(parser_results[at - 1], ('error', 'OwnershipError'))
            else:
                self.assertEqual(parser_results[at - 1][:2], ('response', attempted_statuses[at - 1]))

    def test_two_controls_and_all_34_invalid_boundary_cases(self):
        positives = ((10, 'normal'), (10, 'absent204-normal'))
        negatives = (
            *((10, case) for case in ('eof', 'cr', 'lf')),
            *((10, case) for case in ('absent204-eof', 'absent204-cr', 'absent204-lf')),
            *((11, case) for case in ('eof', 'cr', 'lf')),
            *((14, case) for case in ('eof', 'cr', 'lf')),
            *((at, case) for at in (10, 11, 14)
              for case in ('malformed-header', 'missing-proof', 'duplicate')),
            *((at, case) for at in (10, 11)
              for case in ('transfer', 'mixed', 'invalid-length', 'nonzero-length')),
            (11, 'missing-length'),
            *((14, case) for case in ('short-length', 'bad-chunk', 'truncated-chunk', 'bad-end')),
        )
        self.assertEqual(len(positives), 2)
        self.assertEqual(len(negatives), 34)
        self.assertEqual(len(set(negatives)), 34)
        for at, case in positives:
            with self.subTest(positive=(at, case)):
                self.run_case(at, case)
        for at, case in negatives:
            with self.subTest(negative=(at, case)):
                self.run_case(at, case)
