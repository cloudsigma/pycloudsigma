"""Synthetic HTTPAdapter replies; real Requests hooks, SDK decoding and CLI."""
import contextlib
import copy
import io
import json
import unittest
import uuid
from unittest.mock import patch

import requests
import urllib3
from cloudsigma import errors, resource
from urllib3._collections import HTTPHeaderDict

from test_legacy_wire import ABSENT, DIGEST, KEY, METHODS, OTHER, OWNER, Wire, encode, legacy


LOGIN = 'private-user@example.invalid'
BASIC = requests.auth._basic_auth_str(LOGIN, 'private-pass')
PROFILE = legacy.ENDPOINT + 'profile/'
SUMMARY = legacy.ENDPOINT + 'tags/?limit=100'
DETAIL = legacy.ENDPOINT + 'tags/' + KEY + '/'
HTML = 'text/html; charset=utf-8'
PAIR = ['profile', 'summary'] * 2
SEQUENCE = METHODS[:4] + PAIR + METHODS[4:] + PAIR


class Provider:
    def __init__(self, change):
        self.change = change
        self.calls = []
        self.tags = Wire('tags', lambda n, r, v, w: v)
        self.drive = Wire('drive', lambda n, r, v, w: v)
        self.drive.value.update(uuid=OTHER, resource_uri=f'/api/2.0/drives/{OTHER}/')
        self.unrelated = dict(uuid=OTHER, resource_uri=f'/api/2.0/tags/{OTHER}/', name='private-other')
        self.requests = []

    def send(self, adapter, request, **options):
        self.requests.append((request, options))
        url = request.url
        self.calls.append({PROFILE: 'profile', SUMMARY: 'summary'}.get(url, request.method))
        n = len(self.calls)
        status, mime = 200, 'application/json'
        if url == PROFILE:
            value = dict(email=LOGIN, uuid=OWNER)
        elif url == SUMMARY:
            rows = [self.unrelated.copy()]
            if not self.tags.deleted:
                rows.append(copy.deepcopy(self.tags.value))
            value = dict(meta=dict(limit=100, offset=0, total_count=len(rows)), objects=rows)
        else:
            wire = self.drive if '/drives/' in url else self.tags
            reply = wire.send(request, **options)
            status, data = reply.status_code, reply.raw.read()
            value = json.loads(data) if data else data
            if status == 404 and wire is self.tags:
                value, mime = b'', HTML
        headers = HTTPHeaderDict({'Content-Type': mime, 'X-API-Version': 'test',
                                  'X-Request-ID': f'private-request-{n}'})
        if status == 201:
            headers['Location'] = legacy.ENDPOINT + wire.kind + '/' + wire.value['uuid'] + '/'
        status, value = self.change(n, status, value, headers, self)
        data = value if isinstance(value, bytes) else encode(value)
        if 'omit-length' in headers:
            del headers['omit-length']
        elif 'Content-Length' not in headers:
            headers['Content-Length'] = str(len(data))
        raw = urllib3.response.HTTPResponse(body=io.BytesIO(data), status=status, headers=headers,
                                            preload_content=False, decode_content=False,
                                            request_method=request.method)
        return adapter.build_response(request, raw)


def exercise(change=lambda n, s, v, h, p: (s, v), cases='tags'):
    provider = Provider(change)

    def adapter(self, request, **kwargs):
        return provider.send(self, request, **kwargs)

    env = {'CLOUDSIGMA_QA_USERNAME': LOGIN, 'CLOUDSIGMA_QA_PASSWORD': 'private-pass',
           'CLOUDSIGMA_QA_ALLOW_MUTATIONS': 'true', 'CLOUDSIGMA_QA_SCENARIOS': cases}
    out, err = io.StringIO(), io.StringIO()
    run = legacy.run_scenario
    with patch.object(requests.adapters.HTTPAdapter, 'send', adapter), \
            patch.object(legacy, 'run_scenario', side_effect=lambda *a, **kw: run(*a, **kw, sleep=lambda _: None)), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = legacy.main(env)
    if err.getvalue() or any(x in out.getvalue() for x in (
            KEY, OWNER, OTHER, BASIC, 'private-', 'resource_id', 'Traceback', 'https://')):
        raise AssertionError('private information in public result')
    return code, out.getvalue().encode(), provider


class TagContrastTests(unittest.TestCase):
    def check(self, change, *, success=False, deletes=1, cases='tags'):
        code, raw, provider = exercise(change, cases)
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(code, 0 if success else 1)
        self.assertEqual(rows[-1]['status'], 'passed' if success else 'failed')
        self.assertEqual(provider.calls.count('DELETE'), deletes)
        for wire in (provider.tags, provider.drive):
            for method in ('POST', 'PUT', 'DELETE'):
                self.assertLessEqual(wire.methods.count(method), 1)
        if not success:
            self.assertNotIn('delete_and_confirm_absence', rows[-1]['checks'])
            self.assertFalse(rows[-1]['cleanup'].get('absence_confirmed'))
        return provider, rows

    def test_exact_candidate_two_pairs_then_drive_no_receipt_change(self):
        for mime in (HTML, 'TEXT/HTML;CHARSET="UTF-8"'):
            def change(n, s, v, h, p):
                if n == 11:
                    h['Content-Type'] = mime
                if n in (8, 15):
                    v['objects'].reverse()
                return s, v
            provider, rows = self.check(change, success=True, cases='tags,drive', deletes=2)
            self.assertEqual(provider.calls, SEQUENCE + METHODS)
            self.assertEqual(len(rows), 6)
            self.assertEqual(rows[1]['resource_sha256'], DIGEST)
            self.assertEqual(rows[2], dict(scenario='tags', run_name=rows[0]['run_name'],
                                          resource_sha256=DIGEST, status='passed',
                                          checks=['create', 'read_created', 'update', 'read_updated',
                                                  'delete_and_confirm_absence'],
                                          cleanup={'status': 'deleted', 'absence_confirmed': True}))
            for i, (request, options) in enumerate(provider.requests[:15]):
                url = {'profile': PROFILE, 'summary': SUMMARY, 'POST': legacy.ENDPOINT + 'tags/'}.get(
                    SEQUENCE[i], DETAIL)
                self.assertEqual(request.url, url)
                self.assertEqual(request.headers['Authorization'], BASIC)
                self.assertNotIn('Cookie', request.headers)
                self.assertEqual(request.headers['Accept-Encoding'], 'identity')
                self.assertEqual((options['verify'], options['stream'], options['timeout'], bool(options['proxies'])),
                                 (True, True, (5, 10), False))
                if url in (PROFILE, SUMMARY):
                    self.assertEqual((request.method, request.body), ('GET', None))

    def test_short_complete_target_to_empty_inventory_and_delayed_absence(self):
        def change(n, s, v, h, p):
            if p.calls[-1] == 'summary':
                v['objects'] = [{k: row[k] for k in ('uuid', 'name', 'resource_uri')}
                                for row in v['objects'] if row['uuid'] == KEY]
                v['meta'].update(total_count=len(v['objects']), next=None, previous=None)
            if n == 11:
                h['Content-Type'] = 'application/json'
                return 200, p.tags.value
            return s, v
        provider, _ = self.check(change, success=True)
        self.assertEqual(provider.calls, SEQUENCE[:11] + ['GET'] + PAIR)

    def test_html_never_applies_to_creation_predelete_delete_or_drive(self):
        for at in (2, 4, 9, 10, 22):
            def change(n, s, v, h, p):
                if n == at:
                    h['Content-Type'] = HTML
                    return 404, b''
                return s, v
            with self.subTest(at=at):
                provider, _ = self.check(change, deletes=int(at >= 10) + int(at == 22), cases='tags,drive')
                self.assertEqual(len(provider.calls), at)

    def test_candidate_requires_exact_empty_utf8_html_and_explicit_zero_length(self):
        for mime, body in [(HTML, b' '), (HTML, b'<html>'), (HTML, b'{}'), (HTML, b'\x00')] + [
                (mime, b'') for mime in ('text/html', 'text/plain', 'text/html; charset=latin1',
                                       HTML + ';charset=utf-8', HTML + ';', HTML + ', application/json',
                                       'text/html; charset=utf8', 'text/html; charset="utf-8')]:
            def change(n, s, v, h, p):
                if n == 11:
                    h['Content-Type'] = mime
                    return s, body
                return s, v
            with self.subTest(mime=mime, body=body):
                provider, _ = self.check(change)
                self.assertEqual(provider.calls, SEQUENCE[:11])

    def test_conflicting_ambiguous_framing_or_provider_headers_fail_closed(self):
        for at in (11, 13):
            for key, value in [('omit-length', '1'), ('Content-Length', '00'), ('Content-Length', '5'),
                               ('Content-Encoding', 'gzip'), ('Transfer-Encoding', 'chunked'), ('Location', '/'),
                               ('Content-Location', '/'), ('Retry-After', '2'), ('RateLimit-Remaining', '0'),
                               ('X-RateLimit-Remaining', ' 0'), ('Content-Range', 'bytes 0-1/2'),
                               ('WWW-Authenticate', 'Basic'), ('Proxy-Authenticate', 'Basic'), ('Refresh', '1'),
                               ('Age', '1'), ('Link', 'next'), ('Set-Cookie', 'a=b'), ('X-API-Version', None),
                               ('X-Request-ID', None), ('X-API-Version', 'different'), ('X-Request-ID', ''),
                               ('X-Request-ID', 'private-request-1')]:
                def change(n, s, v, h, p):
                    if n == at:
                        if value is None:
                            del h[key]
                        else:
                            h[key] = value
                    return s, v
                with self.subTest(at=at, key=key, value=value):
                    provider, _ = self.check(change)
                    self.assertEqual(len(provider.calls), at)

    def test_duplicate_raw_headers_and_json_keys_at_each_boundary(self):
        for at in (1, 4, 5, 6, 8, 9, 10, 11, 12, 13, 15):
            for field in ('Content-Type', 'X-API-Version', 'X-Request-ID', 'Content-Length'):
                def change(n, s, v, h, p):
                    if n == at:
                        if field == 'Content-Length':
                            h[field] = str(len(v if isinstance(v, bytes) else encode(v)))
                        h.add(field.lower(), h[field])
                    return s, v
                with self.subTest(at=at, field=field):
                    early = at in (1, 4, 9) and field in ('Content-Type', 'Content-Length')
                    self.check(change, deletes=int(not early))
        for at in (5, 6, 7, 8, 12, 13, 14, 15):
            def change(n, s, v, h, p):
                if n == at:
                    return s, encode(v).replace(b'"uuid":', b'"uuid":null,"uuid":', 1)
                return s, v
            with self.subTest(at=at):
                self.check(change)

    def test_missing_pre_inventory_still_cleans_but_never_confirms_html(self):
        for at in (5, 6, 7, 8):
            for ordinary in (False, True):
                def change(n, s, v, h, p):
                    if n == at:
                        raise requests.Timeout('private-timeout')
                    if s == 404 and ordinary:
                        h['Content-Type'] = 'application/json'
                        return s, [ABSENT]
                    return s, v
                with self.subTest(at=at, ordinary=ordinary):
                    provider, _ = self.check(change, success=ordinary)
                    self.assertEqual(provider.calls, SEQUENCE[:at] + METHODS[4:])

    def test_identity_and_isolation_conflicts_block_delete_after_inventory(self):
        for at in (5, 6, 7, 8, 9):
            for variant in ('owner', 'name', 'occupied'):
                def change(n, s, v, h, p):
                    if n == at:
                        if n in (5, 7):
                            v.update(uuid=OTHER) if variant == 'owner' else v.update(email='other')
                        else:
                            row = v['objects'][-1] if n != 9 else v
                            row.update({'owner': dict(owner={'uuid': OTHER}), 'name': dict(name=p.tags.original),
                                        'occupied': dict(resources=[{}])}[variant])
                    return s, v
                with self.subTest(at=at, variant=variant):
                    provider, _ = self.check(change, deletes=0)
                    self.assertEqual(len(provider.calls), at)

    def test_unchanged_unrelated_rows_and_loss_of_uuid_and_both_names(self):
        for at in (6, 8, 13, 15, 'both-post'):
            for variant in ('missing', 'replaced', 'renamed', 'old', 'new', 'extra', 'target'):
                def change(n, s, v, h, p):
                    if n == at or (at == 'both-post' and n in (13, 15)):
                        rows = v['objects']
                        if variant == 'missing':
                            rows.clear()
                        elif variant == 'replaced':
                            rows[0].update(uuid=OWNER, resource_uri=f'/api/2.0/tags/{OWNER}/')
                        elif variant == 'extra':
                            rows.append(dict(uuid=OWNER, name='extra', resource_uri=f'/api/2.0/tags/{OWNER}/'))
                        elif variant == 'target':
                            rows.append(p.tags.value)
                        else:
                            rows[0]['name'] = {'renamed': 'different', 'old': p.tags.original,
                                               'new': p.tags.value['name']}[variant]
                        v['meta']['total_count'] = len(rows)
                    return s, v
                with self.subTest(at=at, variant=variant):
                    _, rows = self.check(change, cases='tags,drive')
                    self.assertEqual(len(rows), 3)
                    if at not in (6, 8):
                        self.assertEqual(rows[-1]['cleanup_evidence'], dict(
                            phase='absence_response', status_code=404, delete_status=204, reason='inventory'))

    def test_no_partial_inventory_metadata_or_ambiguous_counts(self):
        for at in (6, 13):
            for key, value in [('offset', False), ('offset', 1), ('limit', 0), ('limit', 99), ('limit', 100.0),
                               ('total_count', True), ('total_count', 3), ('total_count', 1.0), ('next', '/'),
                               ('previous', ''), ('partial', False), ('failed', True), ('errors', []),
                               ('limit', None), ('offset', None), ('total_count', None)]:
                def change(n, s, v, h, p):
                    if n == at:
                        if value is None:
                            del v['meta'][key]
                        else:
                            v['meta'][key] = value
                    return s, v
                with self.subTest(at=at, key=key, value=value):
                    self.check(change)

    def test_inventory_schema_bytes_mime_status_and_duplicate_rows(self):
        for at in (8, 15):
            for variant in ('duplicate', 'unknown', 'reference', 'invalid', 'extra', 'nested', 'huge',
                            'utf8', 'nan', 'html', 'error', 'redirect', 'partial', 'auth', 'unavailable'):
                def change(n, s, v, h, p):
                    if n != at:
                        return s, v
                    row = v['objects'][0]
                    if variant == 'duplicate':
                        v['objects'].append(row)
                        v['meta']['total_count'] += 1
                    elif variant == 'unknown':
                        row['failed'] = True
                    elif variant == 'reference':
                        row['resource_uri'] = '/'
                    elif variant == 'invalid':
                        row['uuid'] = OTHER.upper()
                    elif variant == 'extra':
                        v['partial'] = False
                    elif variant == 'nested':
                        row.update(meta={'error_type': 'backend'}, resources=[], owner={'uuid': OWNER})
                    elif variant == 'huge':
                        return s, b' ' * (legacy.MAX_BYTES + 1)
                    elif variant in ('utf8', 'nan'):
                        return s, b'\xff' if variant == 'utf8' else b'{"meta":NaN}'
                    elif variant == 'html':
                        h['Content-Type'] = HTML
                    else:
                        return {'error': 404, 'redirect': 302, 'partial': 206, 'auth': 401, 'unavailable': 503}[variant], v
                    return s, v
                with self.subTest(at=at, variant=variant):
                    self.check(change)

    def test_profile_drift_incomplete_or_error_views_never_confirm(self):
        for at in (12, 14):
            for fields in ({'uuid': OTHER}, {'email': 'another'}, {'uuid': None}, {'owner': {'uuid': OTHER}},
                           {'errors': []}, {'partial': True}, {'meta': {'error_type': 'permission'}}):
                def change(n, s, v, h, p):
                    if n == at:
                        v.update(fields)
                    return s, v
                with self.subTest(at=at, field=next(iter(fields))):
                    self.check(change)

    def test_sdk_error_must_be_fresh_typed_and_bound_to_exact_reply(self):
        get = resource.Tags.get
        for variant in ('transport', 'stale', 'request-id', 'wrong-body', 'no-reply', 'return'):
            def changed(client, identity):
                previous = client.c.resp
                if previous.status_code != 204:
                    return get(client, identity)
                if variant == 'no-reply':
                    raise errors.ClientError('', 404, 'private-request-11')
                try:
                    return get(client, identity)
                except errors.ClientError as exc:
                    if variant == 'transport':
                        error = requests.Timeout('private-timeout')
                        error.status_code = 404
                        raise error
                    if variant == 'stale':
                        client.c.resp = previous
                    if variant == 'request-id':
                        exc.request_id = 'private-request-2'
                    if variant == 'wrong-body':
                        exc.message = 'private-other'
                    if variant == 'return':
                        return None
                    raise
            with self.subTest(variant=variant), patch.object(resource.Tags, 'get', changed):
                provider, _ = self.check(lambda n, s, v, h, p: (s, v))
                self.assertEqual(len(provider.calls), 10 if variant == 'no-reply' else 11)

    def test_proof_requires_prior_ack_and_validated_single_sdk_delete(self):
        for at, status, body in ((1, 201, {}), (9, 404, {}), (10, 200, {}), (10, 202, b''),
                                 (10, 204, b' '), (10, 403, b'')):
            with self.subTest(at=at, status=status):
                provider, _ = self.check(lambda n, s, v, h, p: (status, body) if n == at else (s, v),
                                         deletes=int(at == 10))
                self.assertEqual(len(provider.calls), at)
        delete = resource.Tags.delete
        for dispatch in (True, False):
            def wrong(client, identity):
                if dispatch:
                    delete(client, identity)
                    return True
                return None
            with self.subTest(dispatch=dispatch), patch.object(resource.Tags, 'delete', wrong):
                provider, _ = self.check(lambda n, s, v, h, p: (s, v), deletes=int(dispatch))
                self.assertEqual(len(provider.calls), 9 + int(dispatch))

    def test_fixed_prepared_path_auth_and_cookie_checked_before_send(self):
        prepare = requests.Session.prepare_request
        for at in (5, 8, 9, 10, 11, 13, 15):
            for variant in ('route', 'auth', 'cookie', 'override'):
                count = 0

                def change(session, request):
                    nonlocal count
                    count += 1
                    prepared = prepare(session, request)
                    if count == at:
                        if variant == 'route':
                            prepared.url += '?wrong=1'
                        elif variant == 'auth':
                            prepared.headers['Authorization'] = 'private-other'
                        else:
                            name = 'Cookie' if variant == 'cookie' else 'X-Impersonate'
                            prepared.headers[name] = 'private-cookie'
                    return prepared
                with self.subTest(at=at, variant=variant), patch.object(requests.Session, 'prepare_request', change):
                    provider, _ = self.check(lambda n, s, v, h, p: (s, v), deletes=int(at not in (9, 10)))
                    self.assertTrue(all('?' not in request.url or request.url == SUMMARY
                                        for request, _ in provider.requests))

    def test_interruption_during_optional_sweep_preserves_cleanup_and_failure(self):
        def change(n, s, v, h, p):
            if n == 6:
                raise legacy.AcceptanceInterrupted('private-signal')
            if s == 404:
                h['Content-Type'] = 'application/json'
                return s, ABSENT
            return s, v
        code, raw, provider = exercise(change, cases='tags,drive')
        final = json.loads(raw.splitlines()[-1])
        self.assertEqual(code, 1)
        self.assertEqual(provider.calls, SEQUENCE[:6] + METHODS[4:])
        self.assertEqual(final['status'], 'failed')
        self.assertEqual(final['failure'], {'error_type': 'AcceptanceInterrupted'})
        self.assertEqual(final['cleanup'], {'status': 'deleted', 'absence_confirmed': True})

    def test_no_missing_owner_or_provider_proof_and_no_unknown_delete_retry(self):
        for variant in ('no-owner', 'no-version', 'lost-delete', 'late-conflict', 'partial-detail',
                        'extra-link'):
            def change(n, s, v, h, p):
                if variant == 'no-owner' and n <= 5:
                    del (v['objects'][0] if n == 1 else v)['owner']
                if variant == 'no-version' and n == 1:
                    del h['X-API-Version']
                if variant == 'lost-delete' and n == 10:
                    raise requests.Timeout('private-lost')
                if variant == 'late-conflict' and n == 11:
                    h['Content-Type'] = 'application/json'
                    return 200, dict(p.tags.value, resources=[OTHER])
                if variant == 'extra-link' and n == 9:
                    v['associations'] = [OTHER]
                if variant == 'partial-detail' and n == 9:
                    v['meta']['partial'] = True
                return s, v
            with self.subTest(variant=variant):
                provider, _ = self.check(change, deletes=int(variant not in ('partial-detail', 'extra-link')))
                self.assertEqual(len(provider.calls), {'no-owner': 7, 'no-version': 7, 'lost-delete': 10,
                                                      'late-conflict': 11, 'partial-detail': 9,
                                                      'extra-link': 9}[variant])

    def test_sdk_summary_decode_must_agree_and_return_on_the_same_session(self):
        read = resource.Tags.list_raw
        for variant in ('return', 'stale', 'skip'):
            calls = 0

            def substitute(client, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 2 and variant == 'skip':
                    return {}
                value = read(client, **kwargs)
                if calls == 2:
                    if variant == 'return':
                        value['meta']['offset'] = False
                    else:
                        client.c.resp = None
                return value
            with self.subTest(variant=variant), patch.object(resource.Tags, 'list_raw', substitute):
                provider, _ = self.check(lambda n, s, v, h, p: (s, v))
                self.assertEqual(len(provider.calls), 14 if variant == 'skip' else 15)

    def test_malformed_page_cannot_hide_positive_conflicting_custody(self):
        for at in (5, 6, 7, 8):
            def change(n, s, v, h, p):
                if n == at:
                    if n in (5, 7):
                        v.update(uuid=OTHER, partial=True)
                    else:
                        v['objects'][-1]['resources'] = [OTHER]
                        v['meta']['total_count'] = 1000
                return s, v
            with self.subTest(at=at):
                provider, _ = self.check(change, deletes=0)
                self.assertEqual(len(provider.calls), at)

    def test_wrong_response_uri_history_request_or_method_cannot_cross_calls(self):
        build = requests.adapters.HTTPAdapter.build_response
        for at in (9, 10, 11, 13):
            for variant in ('url', 'request', 'history', 'method'):
                count = 0

                def alter(adapter, request, raw):
                    nonlocal count
                    count += 1
                    reply = build(adapter, request, raw)
                    if count == at:
                        if variant == 'url':
                            reply.url = legacy.ENDPOINT
                        elif variant == 'request':
                            reply.request = request.copy()
                        elif variant == 'history':
                            reply.history = [requests.Response()]
                        else:
                            reply.request.method = 'POST'
                    return reply
                with self.subTest(at=at, variant=variant), patch.object(
                        requests.adapters.HTTPAdapter, 'build_response', alter):
                    provider, _ = self.check(lambda n, s, v, h, p: (s, v), deletes=int(at != 9))
                    self.assertEqual(len(provider.calls), at)

    def test_exact_single_page_limit_and_no_pagination_following(self):
        for size in (100, 101):
            def change(n, s, v, h, p):
                if p.calls[-1] == 'summary':
                    for i in range(1, size - 1):
                        key = str(uuid.UUID(int=i))
                        v['objects'].append(dict(name=str(i), uuid=key, resource_uri=f'/api/2.0/tags/{key}/'))
                    v['meta']['total_count'] = len(v['objects'])
                return s, v
            with self.subTest(size=size):
                provider, _ = self.check(change, success=size == 100)
                self.assertEqual(provider.calls, SEQUENCE if size == 100 else SEQUENCE[:6] + METHODS[4:])
