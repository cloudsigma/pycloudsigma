"""Exercise the real HTTP/1.1 parser, urllib3, Requests hooks and installed SDK in memory."""
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import requests
import urllib3

import test_tag_contrast as t


class Peer:
    """Only the byte source is fake; no socket, provider, or persisted response."""
    def __init__(self, data):
        self.stream = io.BytesIO(data)

    def settimeout(self, timeout):
        pass

    def sendall(self, data):
        pass

    def makefile(self, mode):
        return self.stream

    def close(self):
        pass


def chunk(data):
    return b'%X\r\n%b\r\n' % (len(data), data)


def framed(data):
    return chunk(data[:1]) + chunk(data[1:]) + b'0\r\n\r\n'


def parsed(request, status, fields, body):
    wire = b'HTTP/1.1 %d test\r\n' % status
    wire += ''.join(f'{key}: {value}\r\n' for key, value in fields).encode('latin1')
    conn = urllib3.connection.HTTPConnection('fixture.invalid')
    conn.sock = Peer(wire + b'\r\n' + body)
    conn.request(request.method, '/', preload_content=False, decode_content=False)
    return conn.getresponse()


def full_profile():
    blocks = json.loads((Path(__file__).resolve().parents[1] / 'api_contract/sources/profile.json').read_text())
    return next(b['fixture_payload'] for b in blocks['blocks'] if b['anchor'] == 'listing'
                and b.get('status_code') == 200 and 'fixture_payload' in b)


class TagHeaderTests(unittest.TestCase):
    def run_wire(self, *, change=None, adjust=None, mutate=None, success=False, deletes=1, lengths=False):
        original = requests.adapters.HTTPAdapter.build_response
        parsed_calls = []

        def build(adapter, request, fixture):
            if '/drives/' in request.url:
                return original(adapter, request, fixture)
            n = len(parsed_calls) + 1
            fields = fixture.headers
            # Re-encode the synthetic fixture before building the real unread response.
            body = fixture._fp.getvalue()
            fields.add('Vary', 'Accept-Encoding,\tOrigin')
            fields.add('vArY', 'Cookie')
            if fixture.status in (200, 201) and not lengths:
                del fields['Content-Length']
                fields['Transfer-Encoding'] = 'ChUnKeD'
                body = framed(body)
            if fixture.status == 204:
                del fields['Content-Length']
            if adjust:
                body = adjust(n, fields, body)
            raw = parsed(request, fixture.status, list(fields.items()), body)
            parsed_calls.append(raw)
            reply = original(adapter, request, raw)
            if mutate:
                mutate(n, reply)
            return reply

        with patch.object(requests.adapters.HTTPAdapter, 'build_response', build):
            code, out, provider = t.exercise(change or (lambda n, s, v, h, p: (s, v)), cases='tags,drive')
        self.assertEqual(len(parsed_calls), len(provider.calls) - len(provider.drive.methods))
        records = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(code, int(not success))
        self.assertEqual(provider.tags.methods.count('DELETE'), deletes)
        self.assertEqual(len(records), 6 if success else 3)
        self.assertEqual(provider.drive.methods, t.METHODS if success else [])
        self.assertEqual(records[2]['status'], 'passed' if success else 'failed')
        self.assertEqual(bool(records[2]['cleanup'].get('absence_confirmed')), success)
        if success:
            self.assertEqual(provider.calls, t.SEQUENCE + t.METHODS)
            self.assertTrue(all('cleanup_evidence' not in row for row in records))
            self.assertTrue(all(raw.closed for raw in parsed_calls))
        return len(parsed_calls), records[2]

    def test_paired_chunked_json_and_vary_with_full_profile_and_unchanged_drive(self):
        profile = full_profile()

        def change(n, status, value, headers, provider):
            if provider.calls[-1] == 'profile':
                value = {**profile, **value, 'meta': {'notifications': {'enabled': False}, 'language': 'en'}}
            return status, value
        self.run_wire(change=change, success=True)

    def test_explicit_lengths_with_repeated_and_combined_vary(self):
        self.run_wire(success=True, lengths=True)

    def test_vary_requires_nonempty_field_names_on_every_line(self):
        for field in ('', ' ', '*', 'A, *', 'A,,B', 'B,', ',B', 'A B', 'A:B', '"Origin"', 'A\x01', 'A/B'):
            def adjust(n, headers, body):
                if n == 14:
                    headers.add('Vary', field)
                return body
            with self.subTest(field=field):
                self.assertEqual(self.run_wire(adjust=adjust)[0], 14)

    def test_vary_requires_exact_order_case_and_join_and_no_collapsed_other_field(self):
        for replacement in ('Cookie', 'Cookie, Accept-Encoding,\tOrigin', 'Accept-Encoding,\tOrigin,Cookie',
                            'Accept-Encoding,\tOrigin, cookie', None):
            def mutate(n, reply):
                if n == 13:
                    if replacement is None:
                        del reply.headers['Vary']
                    else:
                        reply.headers['Vary'] = replacement
            with self.subTest(replacement=replacement):
                self.assertEqual(self.run_wire(mutate=mutate)[0], 13)

    def test_no_other_repeated_fields_or_ambiguous_transfer(self):
        for key in ('Cache-Control', 'Unknown', 'Content-Type', 'Content-Encoding', 'X-API-Version',
                    'X-Request-ID', 'Transfer-Encoding'):
            def adjust(n, headers, body):
                if n == 12:
                    headers.setdefault(key, 'identity')
                    headers.add(key.lower(), headers[key])
                return body
            with self.subTest(key=key):
                self.assertEqual(self.run_wire(adjust=adjust)[0], 12)

    def test_no_mixed_or_unknown_codings_cookies_auth_proxy_or_redirect(self):
        for key, value in [('Transfer-Encoding', v) for v in ('chunked, chunked', 'gzip, chunked',
                                                              'chunked, gzip', 'gzip', 'identity', '')] + [
                ('Content-Length', '0'), ('Content-Encoding', 'gzip'), ('Content-Type', 'text/html'),
                ('Set-Cookie', 'x=y'), ('Proxy-Authenticate', 'Basic'), ('WWW-Authenticate', 'Basic'),
                ('Trailer', 'Content-Length'), ('Location', '/'), ('Retry-After', '0'), ('Age', '1')]:
            def adjust(n, headers, body):
                if n == 14:
                    headers[key] = value
                return body
            with self.subTest(key=key, value=value):
                self.assertEqual(self.run_wire(adjust=adjust)[0], 14)

    def test_chunk_grammar_exact_delimiters_no_trailers_or_early_eof(self):
        for variant in (lambda b: b[:-1], lambda b: b[:-2], lambda b: b[:-5], lambda b: b[:-6],
                        lambda b: b[:4], lambda b: b.replace(b'\r\n', b'\n', 1),
                        lambda b: b[:4] + b'xx' + b[6:], lambda b: b[:-5] + b'0\r\nSet-Cookie: x=y\r\n\r\n',
                        lambda b: b[:-5] + b'0\n\n', lambda b: b'0\r\n\r\n',
                        *(lambda b, prefix=x: prefix + b[1:] for x in (
                            b'', b'Z', b'1;bad', b'+1', b'-1', b' 1', b'0x1', b'1 ', b'1' * 17))):
            def adjust(n, headers, body):
                return variant(body) if n == 15 else body
            calls, record = self.run_wire(adjust=adjust)
            self.assertEqual(calls, 15)
            self.assertEqual(record['cleanup_evidence']['reason'], 'inventory')

    def test_bound_before_reading_declared_chunk_and_limit_metadata_overhead(self):
        for wire in (b'FFFFFFFFFFFFFFFF\r\n', b'100001\r\n', chunk(b' ') * 4097):
            def adjust(n, headers, body):
                return wire + body if n == 12 else body
            self.assertEqual(self.run_wire(adjust=adjust)[0], 12)

    def test_total_payload_limit_includes_all_chunks_and_preserves_exact_limit(self):
        for extra in (0, 1):
            def change(n, status, value, headers, provider):
                if n == 14:
                    value = t.encode(value).ljust(t.legacy.MAX_BYTES + extra)
                return status, value
            self.run_wire(change=change, success=not extra)

    def test_unread_consistent_parser_required_not_buffered_or_dechunked_bytes(self):
        for mode in ('consumed', 'preloaded', 'partial', 'no-message', 'version', 'decoder', 'not-chunked',
                     'parser-cookie', 'parser-length', 'parser-vary', 'parser-status'):
            def mutate(n, reply):
                if n != 12:
                    return
                if mode == 'consumed':
                    reply._content_consumed = True
                elif mode == 'preloaded':
                    reply._content = reply.raw.read(t.legacy.MAX_BYTES + 1)
                elif mode == 'partial':
                    reply.raw.read(1)
                elif mode == 'no-message':
                    reply.raw._original_response = None
                elif mode == 'version':
                    reply.raw.version = 10
                elif mode == 'decoder':
                    reply.raw.chunked = False
                elif mode == 'parser-cookie':
                    reply.raw._original_response.msg['Set-Cookie'] = 'x=y'
                elif mode == 'parser-length':
                    reply.raw._original_response.msg['Content-Length'] = '1'
                elif mode == 'parser-vary':
                    reply.raw._original_response.msg['Vary'] = 'Other'
                elif mode == 'parser-status':
                    reply.raw._original_response.status = 401
                else:
                    reply.raw._original_response.chunked = False
            with self.subTest(mode=mode):
                self.assertEqual(self.run_wire(mutate=mutate)[0], 12)

    def test_no_chunked_delete_or_miss_even_if_zero_and_no_implicit_miss_length(self):
        for at, chunked in ((10, True), (11, True), (11, False)):
            def adjust(n, headers, body):
                if n == at:
                    headers.pop('Content-Length', None)
                    if chunked:
                        headers['Transfer-Encoding'] = 'chunked'
                        return b'0\r\n\r\n'
                return body
            with self.subTest(at=at, chunked=chunked):
                self.assertEqual(self.run_wire(adjust=adjust)[0], at)

    def test_chunked_identity_conflict_blocks_mutation_and_nested_errors_deny_credit(self):
        for at, field in ((5, {'uuid': t.OTHER}), (7, {'email': 'changed'}), (12, {'meta': {'errors': []}}),
                          (14, {'services': [{'partial': True}]}), (14, {'error_type': 'permission'})):
            def change(n, status, value, headers, provider):
                if n == at:
                    value.update(field)
                return status, value
            with self.subTest(at=at):
                self.assertEqual(self.run_wire(change=change, deletes=int(at > 10))[0], at)

    def test_corrupt_fresh_predelete_detail_blocks_delete_even_after_optional_read_failure(self):
        for missing in (False, True):
            def adjust(n, headers, body):
                if missing and n == 5:
                    headers.pop('X-API-Version')
                return body[:-2] if n == (6 if missing else 9) else body
            self.assertEqual(self.run_wire(adjust=adjust, deletes=0)[0], 6 if missing else 9)

    def test_explicit_length_still_rejects_truncation_missing_or_duplicate_framing(self):
        for mode in ('short', 'missing', 'double', 'composed', 'too-large'):
            def adjust(n, headers, body):
                if n == 13:
                    if mode == 'short':
                        return body[:-1]
                    if mode == 'missing':
                        del headers['Content-Length']
                    elif mode == 'double':
                        headers.add('content-length', headers['Content-Length'])
                    elif mode == 'composed':
                        headers['Content-Length'] = f'{len(body)}, {len(body)}'
                    else:
                        headers['Content-Length'] = str(t.legacy.MAX_BYTES + 1)
                return body
            with self.subTest(mode=mode):
                self.assertEqual(self.run_wire(adjust=adjust, lengths=True)[0], 13)

    def test_invalid_framing_rejected_before_body_read_or_buffer(self):
        for mode in ('length', 'auth', 'cookie', 'coding', 'vary', 'big-chunk'):
            reads = []

            def adjust(n, headers, body):
                if n == 14:
                    if mode == 'big-chunk':
                        return b'100001\r\n' + body
                    key, value = {'length': ('Content-Length', '1'), 'auth': ('WWW-Authenticate', 'Basic'),
                                  'cookie': ('Set-Cookie', 'x=y'), 'coding': ('Content-Encoding', 'gzip'),
                                  'vary': ('Vary', 'x,,y')}[mode]
                    headers[key] = value
                return body

            def mutate(n, reply):
                if n == 14:
                    stream = reply.raw._original_response.fp
                    for attr in ('read', 'readline'):
                        method = getattr(stream, attr)

                        def track(size=-1, op=method):
                            reads.append(size)
                            return op(size)
                        setattr(stream, attr, track)
            with self.subTest(mode=mode):
                self.assertEqual(self.run_wire(adjust=adjust, mutate=mutate)[0], 14)
                self.assertEqual(reads, [19] if mode == 'big-chunk' else [])
