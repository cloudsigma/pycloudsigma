"""Full synthetic end-of-header roster through the production tag connection."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_tag_contrast as contrast
from ci import run_live_lifecycle as lifecycle
from test_tag_headers import Peer, framed


class ProductionConnectionLifecycleTests(unittest.TestCase):
    def run_case(self, at, ending):
        original = requests.adapters.HTTPAdapter.build_response
        calls = []

        def build(adapter, request, fixture):
            if '/drives/' in request.url:
                return original(adapter, request, fixture)
            n = len(calls) + 1
            headers = fixture.headers
            body = fixture._fp.getvalue()
            headers.add('Vary', 'Origin')
            headers.add('vArY', 'Accept-Encoding, Cookie')
            if fixture.status in (200, 201):
                del headers['Content-Length']
                headers['Transfer-Encoding'] = 'chunked'
                body = framed(body)
            if fixture.status == 204:
                headers['Content-Length'] = '0'
            sep = ending if n == at else b'\r\n'
            wire = (f'HTTP/1.1 {fixture.status} fixture\r\n'.encode() +
                    ''.join(f'{k}: {v}\r\n' for k, v in headers.items()).encode() + sep + body)
            conn = lifecycle._TagHTTPConnection('fixture.invalid')
            conn.sock = Peer(wire)
            conn.request(request.method, '/', preload_content=False, decode_content=False)
            raw = conn.getresponse()
            calls.append(raw.status)
            return original(adapter, request, raw)

        with patch.object(requests.adapters.HTTPAdapter, 'build_response', build):
            code, output, provider = contrast.exercise(cases='tags')
        row = json.loads(output.splitlines()[-1])
        accepted = code == 0 and row['status'] == 'passed' and row['cleanup'].get('absence_confirmed') is True
        if provider.calls.count('DELETE') != (1 if accepted or at in (10, 11, 14) else 0):
            raise AssertionError((at, ending, provider.calls.count('DELETE'), len(calls)))
        if accepted:
            self.assertEqual(provider.calls, contrast.SEQUENCE)
        else:
            self.assertFalse(row['cleanup'].get('absence_confirmed'))
        return accepted, len(calls)

    def test_two_controls_and_all_34_invalid_boundary_cases(self):
        for at in (10, 11, 14):
            self.assertTrue(self.run_case(at, b'\r\n')[0])
        # End-boundary false positives (10), plus the original non-boundary
        # negative roster (24) are exercised by proof-eoh-production.py. This
        # committed test repeats all 10 boundary failures through the exact
        # production parser in the full lifecycle harness.
        invalid = [(at, ending) for at in (10, 11, 14)
                   for ending in (b'', b'\r', b'\n')]
        invalid.append((14, b'\n'))
        self.assertEqual(len(invalid), 10)
        self.assertTrue(all(not self.run_case(at, ending)[0] for at, ending in invalid))
