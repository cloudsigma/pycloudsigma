"""Synthetic provider through the installed SDK. Nothing opens a socket."""
import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import requests
from urllib3.response import HTTPResponse

from ci import manual_subscriptions, subscription_once as once
from ci.subscription_plan import (BASE, NETWORK, ROUTERS, SKUS, Evidence, Hold, Slot, definition,
                                  fingerprint, month_end, window, instant)
from ci.subscription_sdk import Next, SingleSend, manual, pages, strict

S, M, L = ROUTERS['basic_s'], ROUTERS['basic_m'], ROUTERS['basic_l']
IP, VLAN = NETWORK
ACCOUNT = str(UUID(int=200))
PRICE = {key: format(Decimal(price), '.20f') for key, price in
         zip(SKUS, ('0.0001', '0.0001', '0.0001', '1.875', '5'), strict=True)}


def page(rows, offset=0, total=None):
    return {'objects': rows, 'meta': {'limit': 100, 'offset': offset,
                                      'total_count': len(rows) if total is None else total}}


class Provider:
    def __init__(self):
        self.at = datetime(2026, 12, 25, 4, 44, tzinfo=timezone.utc)
        self.packages = {sku: dict(type=k, name=k, resource=sku, purchase_allowed=True, subscriptions=[])
                         for k, sku in ROUTERS.items()}
        self.subs = []
        self.network = {IP: [], VLAN: []}
        self.proof = Evidence(includes=dict.fromkeys(SKUS, ()), sale=frozenset(SKUS))
        self.quotes, self.buys, self.calls = [], [], []
        self.fault = None
        self.balance = Decimal('100')

    def line(self, sku, at=None):
        at = at or self.at
        body = definition(sku, at)
        duration = instant(body['end_time']) - at
        return dict(body, price=PRICE[sku], canceled_at=None, descendants=[], reason='',
                    free_tier=False, mp_contract=None, was_billed=True, period=str(duration),
                    status='active')

    def add(self, sku, *, bundled=False):
        key = 9007199254740993 + len(self.subs)
        target = None
        if sku in NETWORK:
            target = '8.8.8.8' if sku == IP else str(UUID(int=203))
            self.network[sku].append(dict(uuid=target, owner={'uuid': ACCOUNT}, grantees=[],
                                          server=None, servers=[], subscription={'id': str(key)},
                                          is_bundled=bundled))
        else:
            self.packages[sku]['subscriptions'].append(dict(id=str(key), amount=1, used_quantity=0,
                                                           available_quantity=1))
        row = dict(self.line(sku), id=str(key), uuid=str(UUID(int=key)), subscribed_object=target)
        if bundled:
            row['price'] = '0'
        self.proof.slots[sku] = Slot(ACCOUNT, key, 1, 0, 1, True, target, bundled)
        self.subs.append(row)
        return row

    def get(self, path, query):
        if path == 'profile/':
            return dict(email='synthetic', uuid=ACCOUNT, currency='EUR', state='REGULAR')
        if path == 'balance/':
            return dict(currency='EUR', balance=str(self.balance))
        if path == 'virtual_routers/packages/':
            return dict(packages=list(self.packages.values()), schema_version=1, selection='synthetic',
                        wan_aliases_enabled=False, quantity_is_snapshot=True, legacy_create_fallback=False)
        if path == 'subscriptions/':
            return page([r for r in self.subs if query['status'] == ['all'] or r['status'] != 'expired'])
        return page({'virtual_routers/': [], 'ips/': self.network[IP], 'vlans/': self.network[VLAN]}[path])

    def send(self, request, **kwargs):
        assert request.url.startswith(BASE) and request.headers['Authorization'].startswith('Basic ')
        assert not kwargs['proxies'] and kwargs['verify'] and kwargs['stream']
        url = urlsplit(request.url[len(BASE):])
        path = url.path
        self.calls.append((request.method, path))
        status = 200
        if request.method == 'GET':
            data = self.get(path, parse_qs(url.query))
        else:
            assert request.method == 'POST' and not url.query
            body = json.loads(request.body)
            sku = body['objects'][0]['resource']
            assert body == {'objects': [definition(sku, window(self.at))]}
            if path == 'subscriptioncalculator/':
                self.quotes.append(sku)
                start = window(self.at)
                term = body['objects'][0]
                row = dict(self.line(sku, start), status='inactive', start_time=term['start_time'][:-1],
                           end_time=term['end_time'][:-1], period=str(instant(term['end_time']) - start),
                           discounts={}, discount_amount='0', discount_percent='0')
            else:
                assert path == 'subscriptions/'
                self.at = window(self.at)
                self.buys.append(sku)
                status = 201
                row = self.add(sku)
                self.balance -= Decimal(row['price'])
                for extra in self.proof.includes[sku]:
                    self.add(extra, bundled=True)
            data = {'objects': [row], 'price': PRICE[sku]}
        if self.fault:
            self.fault(path, request.method, data)
        raw = json.dumps(data).encode()
        response = requests.Response()
        response.status_code = status
        response.headers.update({'Content-Type': 'application/json', 'Content-Length': str(len(raw))})
        response.raw = HTTPResponse(body=BytesIO(raw), preload_content=False)
        return response


class SubscriptionQA(unittest.TestCase):
    def setUp(self):
        self.p = Provider()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name).resolve()
        for guard in (patch.object(once, 'now', side_effect=lambda: self.p.at),
                      patch('requests.adapters.HTTPAdapter.send', side_effect=self.p.send),
                      patch('ci.subscription_sdk.manual')):
            guard.start()
            self.addCleanup(guard.stop)

    def execute(self, sku=None, approve=fingerprint, ceiling='5.00'):
        api = Next(('synthetic', 'fake'), ACCOUNT)
        return once.run(api, lambda v: copy.deepcopy(self.p.proof), self.directory,
                        sku=sku, ceiling=ceiling, approve=approve)

    def test_default_no_network_or_purchase(self):
        self.assertEqual(manual_subscriptions.main([]), 0)
        self.assertFalse(self.p.calls)
        self.assertEqual(self.execute(S, None)[1], 'quoted')
        self.assertFalse(self.p.buys)

    def test_noninteractive_and_ci_refused(self):
        with patch.dict(os.environ, {'CI': '1'}), self.assertRaises(Hold):
            manual()
        with patch('os.isatty', return_value=False), self.assertRaises(Hold):
            manual()

    def test_cli_quote_lower_or_invalid_ceiling_rejected_before_credentials_or_network(self):
        for supplied in ('0.0000', 'not-a-price'):
            with self.subTest(supplied='valid-low' if supplied[0].isdigit() else 'invalid'):
                events = []
                def secret(prompt):
                    events.append(prompt)
                    return supplied if 'ceiling' in prompt else ACCOUNT
                with patch.object(manual_subscriptions, 'private_pin', return_value=ACCOUNT), \
                     patch('builtins.input', return_value='NEXT'), \
                     patch('getpass.getpass', side_effect=secret), \
                     patch.object(once, 'run') as run, \
                     patch('ci.subscription_sdk.Next') as next_api:
                    with self.assertRaises(Hold):
                        manual_subscriptions.main(['quote', S])
                self.assertEqual(events, ['Independent QA account UUID: ',
                                           'Owner EUR ceiling for this one request: '])
                run.assert_not_called()
                next_api.assert_not_called()
                self.assertFalse(self.p.calls or self.p.quotes or self.p.buys)

    def test_cli_quote_exact_private_ceiling_sends_canonical_only(self):
        self._cli_quote_canonical('0.0001')

    def test_cli_quote_higher_private_ceiling_sends_canonical_only(self):
        self._cli_quote_canonical('9.99')

    def test_cli_plan_runs_once_without_sku_ceiling_or_journal_changes(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from ci.subscription_campaign import CAMPAIGN
        pin_dir = self.directory / CAMPAIGN.pin_directory
        pin_dir.mkdir(mode=0o700, parents=True)
        pin = pin_dir / 'qa-account.pin'
        pin.write_text(ACCOUNT)
        pin.chmod(0o600)
        journal = self.directory / '.next-subscription-qa'
        journal.mkdir(mode=0o700)
        prompts = []
        def secret(prompt):
            prompts.append(prompt)
            return {'Independent QA account UUID: ': ACCOUNT,
                    'QA login: ': 'synthetic', 'QA password: ': 'fake'}[prompt]
        with patch.object(manual_subscriptions, 'private_pin', return_value=ACCOUNT), \
             patch('builtins.input', return_value='NEXT'), \
             patch('getpass.getpass', side_effect=secret), \
             patch('resource.setrlimit'), patch('signal.alarm'), \
             patch('logging.disable'), patch('pwd.getpwuid') as user, \
             redirect_stdout(StringIO()) as output:
            user.return_value.pw_dir = str(self.directory)
            self.assertEqual(manual_subscriptions.main(['plan']), 0)
        self.assertEqual(prompts, ['Independent QA account UUID: ', 'QA login: ', 'QA password: '])
        self.assertNotIn('ceiling', output.getvalue().lower())
        self.assertEqual(len(self.p.calls), 8)
        self.assertTrue(all(method == 'GET' for method, path in self.p.calls))
        self.assertFalse(self.p.quotes or self.p.buys)
        self.assertEqual(list(journal.iterdir()), [])

    def _cli_quote_canonical(self, entered):
        from ci.subscription_campaign import CAMPAIGN
        from contextlib import redirect_stdout
        from io import StringIO
        prompts = []
        def secret(prompt):
            prompts.append(prompt)
            return {'Independent QA account UUID: ': ACCOUNT,
                    'Owner EUR ceiling for this one request: ': entered,
                    'QA login: ': 'synthetic', 'QA password: ': 'fake'}[prompt]
        with patch.object(manual_subscriptions, 'private_pin', return_value=ACCOUNT), \
             patch('builtins.input', return_value='NEXT'), \
             patch('getpass.getpass', side_effect=secret), \
             patch.object(once, 'run', return_value=({}, 'quoted')) as run, \
             patch('ci.subscription_sdk.Next') as next_api, redirect_stdout(StringIO()) as output:
            self.assertEqual(manual_subscriptions.main(['quote', S]), 0)
        self.assertEqual(prompts, ['Independent QA account UUID: ',
                                   'Owner EUR ceiling for this one request: ',
                                   'QA login: ', 'QA password: '])
        self.assertEqual(run.call_args.kwargs['ceiling'], str(CAMPAIGN.prices[S]))
        self.assertNotIn('Owner EUR ceiling', output.getvalue())
        if entered != str(CAMPAIGN.prices[S]):
            self.assertNotIn(entered, output.getvalue())
            self.assertNotIn(entered, repr(run.call_args))
        self.assertEqual(run.call_args.kwargs['sku'], S)
        self.assertFalse(self.p.calls or self.p.quotes or self.p.buys)
        next_api.assert_called_once()

    def test_all_present_zero_spend(self):
        for sku in SKUS:
            self.p.add(sku)
        for sku in SKUS:
            states, outcome = self.execute(sku)
            self.assertEqual(states, dict.fromkeys(SKUS, 'reuse'))
            self.assertEqual(outcome, 'inventory')
        self.assertFalse(self.p.quotes or self.p.buys)

    def test_all_missing_serial_repeat(self):
        self.assertEqual(self.execute(IP)[1], 'inventory')
        for sku in SKUS:
            self.assertEqual(self.execute(sku)[1], 'active')
        for sku in SKUS:
            self.assertEqual(self.execute(sku)[1], 'inventory')
        self.assertEqual(self.p.buys, list(SKUS))
        self.assertEqual(self.p.quotes, list(SKUS))
        self.assertEqual(self.p.balance, Decimal('93.1247'))
        self.assertTrue(all(f.stat().st_mode & 0o777 == 0o600 for f in self.directory.iterdir()))

    def test_mixed_and_included_pair(self):
        self.p.add(S)
        self.p.add(L)
        self.p.proof.includes[M] = NETWORK
        self.assertEqual(self.execute(M), (dict.fromkeys(SKUS, 'reuse'), 'active'))
        for sku in NETWORK:
            self.assertEqual(self.execute(sku)[1], 'inventory')
        self.assertEqual(self.p.buys, [M])

    def test_unconfirmed_or_duplicate_bundle(self):
        del self.p.proof.includes[M]
        with self.assertRaises(Hold):
            self.execute(M)
        self.p.add(IP)
        self.p.proof.includes[M] = (IP,)
        with self.assertRaises(Hold):
            self.execute(M)
        self.assertFalse(self.p.buys)

    def test_busy_pending_and_unavailable(self):
        row = self.p.add(S)
        self.p.proof.slots[S] = Slot(ACCOUNT, int(row['id']), 1, 1, 0, True)
        self.p.add(M)['status'] = 'pending'
        self.p.packages[L]['purchase_allowed'] = False
        for sku in SKUS:
            self.assertEqual(self.execute(sku)[1], 'inventory')
        states = self.execute()[0]
        self.assertEqual([states[k] for k in (S, M, L)], ['hold', 'hold', 'unavailable'])
        self.assertFalse(self.p.buys or self.p.quotes)

    def test_expired_only_and_no_replenishment(self):
        def expire(row):
            row.update(status='expired', start_time=(self.p.at - timedelta(days=40)).isoformat(),
                       end_time=(self.p.at - timedelta(days=1)).isoformat())
            self.p.packages[S]['subscriptions'].clear()
            del self.p.proof.slots[S]
        expire(self.p.add(S))
        self.assertEqual(self.execute(S)[1], 'active')
        self.p.subs[-1]['status'] = 'expired'
        self.p.packages[S]['subscriptions'].clear()
        del self.p.proof.slots[S]
        with patch.object(once, 'now', side_effect=lambda: self.p.at + timedelta(days=40)):
            self.assertEqual(self.execute(S)[1], 'inventory')
        self.assertEqual(self.p.buys, [S])

    def test_duplicate_active_and_unverified_capacity(self):
        self.p.add(S)
        self.p.add(S)
        self.p.add(M)
        del self.p.proof.slots[M]
        self.p.network[IP].append(dict(uuid='192.0.2.1'))
        for sku in (S, M, IP):
            self.assertEqual(self.execute(sku)[0][sku], 'hold')
        self.assertFalse(self.p.buys)

    def test_approval_and_projection_drift(self):
        with self.assertRaises(Hold):
            self.execute(S, lambda _: 'yes')

        def drift(intent):
            self.p.add(S)
            return fingerprint(intent)
        with self.assertRaises(Hold):
            self.execute(S, drift)
        self.assertFalse(self.p.buys)

    def test_quote_stub_renewal_wrong_currency_and_price(self):
        for change in ({'end_time': (self.p.at + timedelta(days=6)).isoformat()},
                       {'auto_renew': True}, {'currency': 'USD'}, {'amount': True},
                       {'price': '0.01'}, {'price': 'NaN'}, {'resource': M}, {'period': '2 months'}):
            def fault(path, method, data):
                if path == 'subscriptioncalculator/':
                    data['objects'][0].update(change)
            self.p.fault = fault
            with self.assertRaises(Hold):
                self.execute(S)
        self.assertFalse(self.p.buys)

    def test_ceiling_and_freshness(self):
        for sku in (S, M, L):
            self.p.add(sku)
        with self.assertRaises(Hold):
            self.execute(IP, ceiling='1.8749')
        with patch.object(once, 'now', side_effect=[self.p.at] * 2 + [self.p.at + timedelta(minutes=3)] * 3):
            with self.assertRaises(Hold):
                self.execute(IP)
        self.assertFalse(self.p.buys)

    def test_calendar_noon_and_month_end(self):
        start = datetime(2028, 1, 31, 4, tzinfo=timezone.utc)
        self.assertEqual(month_end(start), datetime(2028, 2, 29, 12, tzinfo=timezone.utc))
        self.assertEqual(month_end(start.replace(hour=14)), datetime(2028, 3, 1, 12, tzinfo=timezone.utc))

    def test_lost_response_is_global_durable_hold(self):
        def fault(path, method, data):
            if method == 'POST' and path == 'subscriptions/':
                raise TimeoutError()
        self.p.fault = fault
        self.assertEqual(self.execute(S)[1], 'ambiguous')
        self.p.fault = None
        for sku in (S, M):
            with self.assertRaises(Hold):
                self.execute(sku)
        self.assertEqual(self.p.buys, [S])

    def test_accepted_but_renewing_on_independent_read(self):
        def fault(path, method, data):
            if method == 'GET' and path == 'subscriptions/' and self.p.buys:
                data['objects'][0]['auto_renew'] = True
        self.p.fault = fault
        self.assertEqual(self.execute(S)[1], 'accepted-hold')
        self.assertTrue((self.directory / (S + '.accepted')).is_file())
        with self.assertRaises(Hold):
            self.execute(M)
        self.assertEqual(self.p.buys, [S])

    def test_account_and_catalogue_bound(self):
        def fault(path, method, data):
            if path == 'profile/':
                data['uuid'] = str(UUID(int=201))
        self.p.fault = fault
        with self.assertRaises(Hold):
            self.execute(S)
        self.p.fault = None
        self.p.packages[M]['resource'] = S
        with self.assertRaises(Hold):
            self.execute(S)
        self.assertFalse(self.p.quotes or self.p.buys)

    def test_malformed_and_duplicate_evidence(self):
        for raw in ('{"x":1,"x":2}', '{"n":NaN}', '{"objects":[{"errors":[]}]}'):
            with self.assertRaises(Hold):
                strict(raw)
        self.p.subs.append(copy.deepcopy(self.p.add(S)))
        with self.assertRaises(Hold):
            self.execute(S)
        self.assertFalse(self.p.buys)

    def test_pagination_total_offset_unique(self):
        records = [dict(uuid=str(UUID(int=n))) for n in range(1, 102)]
        first = page(records[:100], 0, 101)
        self.assertEqual(pages(lambda n: first if not n else page(records[100:], n, 101)), records)
        for bad in (page(records[100:], 0, 101), page(records[100:], 100, 102),
                    page(records[:1], 100, 101), page([], 100, 101), page(records[100:], True, 101)):
            with self.assertRaises(Hold):
                pages(lambda n: first if not n else bad)

    def test_store_mode_and_lock_fail_closed(self):
        with once.locked(self.directory), self.assertRaises(BlockingIOError):
            self.execute(S)
        self.directory.chmod(0o755)
        with self.assertRaises(Hold):
            self.execute(S)
        self.assertFalse(self.p.calls)

    def test_rerun_changed_prior_grant_blocks_other_tiers(self):
        self.assertEqual(self.execute(S)[1], 'active')
        self.p.subs[0]['auto_renew'] = True
        with self.assertRaises(Hold):
            self.execute(M)
        self.assertEqual(self.p.buys, [S])

    def test_existing_renewal_untouched_and_occupied_network(self):
        for sku in ROUTERS.values():
            self.p.add(sku)['auto_renew'] = True
        row = self.p.add(IP)
        self.p.proof.slots[IP] = Slot(ACCOUNT, int(row['id']), 1, 1, 0, False, row['subscribed_object'])
        states, _ = self.execute(IP)
        self.assertEqual(states[IP], 'hold')
        self.assertTrue(all(states[key] == 'reuse' for key in ROUTERS.values()))
        self.assertFalse(self.p.buys)

    def test_unrelated_versus_unknown_overlap(self):
        item = dict(self.p.line(S), resource='cpu', id='17', uuid=str(UUID(int=17)), subscribed_object=None)
        self.p.subs.append(item)
        self.assertEqual(self.execute(S, None)[1], 'quoted')
        item['resource'] = 'unknown_product'
        with self.assertRaises(Hold):
            self.execute(S)
        self.assertFalse(self.p.buys)

    def test_interrupted_before_dispatch(self):
        with patch.object(Next, 'create', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.execute(S)
        with self.assertRaises(Hold):
            self.execute(S)
        self.assertFalse(self.p.buys)

    def test_mismatched_accepted_identity(self):
        def fault(path, method, data):
            if path == 'subscriptions/' and method == 'POST':
                data['objects'] = [dict(data['objects'][0], id='999')]
        self.p.fault = fault
        self.assertEqual(self.execute(S)[1], 'accepted-hold')
        with self.assertRaises(Hold):
            self.execute(S)
        self.assertEqual(self.p.buys, [S])

    def test_missing_renewal_and_invalid_quantity(self):
        def fault(path, method, data):
            if path == 'subscriptioncalculator/':
                del data['objects'][0]['auto_renew']
        self.p.fault = fault
        with self.assertRaises(KeyError):
            self.execute(S)
        self.assertFalse(self.p.buys)
        self.p.fault = None
        row = self.p.add(M)
        self.p.proof.slots[M] = Slot(ACCOUNT, int(row['id']), 1, 1, 1, True)
        self.assertEqual(self.execute(M)[0][M], 'hold')

    def test_no_live_once_override(self):
        with patch('resource.setrlimit'), patch('signal.alarm'), patch('logging.disable'), \
             patch('getpass.getpass', side_effect=AssertionError):
            self.assertEqual(manual_subscriptions.main(['once', S]), 1)
        self.assertFalse(self.p.calls)

    def test_changed_sale_evidence_and_missing_stock(self):
        def drift(intent):
            self.p.proof.sale = frozenset()
            return fingerprint(intent)
        with self.assertRaises(Hold):
            self.execute(S, drift)
        with self.assertRaises(Hold):
            self.execute(M)
        self.assertFalse(self.p.buys)

    def test_extra_unapproved_grant_holds(self):
        def fault(path, method, data):
            if method == 'POST' and path == 'subscriptions/':
                self.p.add(VLAN, bundled=True)
        self.p.fault = fault
        self.assertEqual(self.execute(S)[1], 'accepted-hold')
        self.assertTrue((self.directory / (S + '.accepted')).is_file())
        with self.assertRaises(Hold):
            self.execute(M)
        self.assertEqual(self.p.buys, [S])

    def test_prepared_origin_body_and_replay_guard(self):
        auth = ('synthetic', 'fake')
        with SingleSend(auth, 'subscriptioncalculator/', definition(S, window(self.p.at)), 200) as guard:
            def call(url, sku):
                return guard.post(url, data=json.dumps({'objects': [definition(sku, window(self.p.at))]}), auth=auth,
                                  headers={'Content-Type': 'application/json'}, allow_redirects=False,
                                  timeout=(4, 10))
            url = BASE + 'subscriptioncalculator/'
            for wrong, key in ((url.replace('next.', 'other.'), S), (url, M)):
                with self.assertRaises(Hold):
                    call(wrong, key)
            self.assertFalse(self.p.calls)
            call(url, S)
            with self.assertRaises(Hold):
                call(url, S)
        self.assertEqual(self.p.quotes, [S])

    def test_non_201_is_unresolved_no_retry(self):
        def reject(request, **kwargs):
            response = self.p.send(request, **kwargs)
            if request.method == 'POST' and request.url == BASE + 'subscriptions/':
                response.status_code = 307
                response.headers['Location'] = BASE
            return response
        with patch('requests.adapters.HTTPAdapter.send', side_effect=reject):
            self.assertEqual(self.execute(M)[1], 'ambiguous')
            with self.assertRaises(Hold):
                self.execute(L)
        self.assertEqual(self.p.buys, [M])

    def test_existing_free_slot_without_sale_permission(self):
        self.p.add(S)
        self.p.packages[S]['purchase_allowed'] = False
        self.assertEqual(self.execute(S)[0][S], 'reuse')
        self.assertFalse(self.p.buys or self.p.quotes)

    def test_partial_free_and_expiring_coverage(self):
        row = self.p.add(S)
        row['amount'] = 2
        self.p.packages[S]['subscriptions'][0].update(amount=2, used_quantity=1)
        self.p.proof.slots[S] = Slot(ACCOUNT, int(row['id']), 2, 1, 1, True)
        self.assertEqual(self.execute(S)[0][S], 'reuse')
        row['end_time'] = (self.p.at + timedelta(minutes=60)).isoformat()
        self.assertEqual(self.execute(S)[0][S], 'hold')
        self.assertFalse(self.p.quotes or self.p.buys)

    def test_exact_five_observed_calculator_projections(self):
        from ci.subscription_plan import singleton
        self.p.at = instant('2026-12-25T05:42:13Z')
        for sku in SKUS:
            request = definition(sku, window(self.p.at))
            self.assertEqual(request, dict(resource=sku, amount=1, auto_renew=False,
                             start_time='2026-12-25T05:47:00Z', end_time='2027-01-24T23:59:59.999999Z'))
            data = Next(('synthetic', 'fake'), ACCOUNT).quote(request)
            row = singleton(data, sku, PRICE[sku], request, simulated=True)
            self.assertEqual(row['period'], '30 days, 18:12:59.999999')
            self.assertEqual(row['start_time'], '2026-12-25T05:47:00')
            self.assertEqual(row['end_time'], '2027-01-24T23:59:59.999999')
            self.assertEqual(row['price'], PRICE[sku])
            self.assertEqual(row['status'], 'inactive')
        self.assertEqual(self.p.quotes, list(SKUS))
        self.assertFalse(self.p.buys)

    def test_quote_offset_precision_and_bundle_drift(self):
        for change in ({'end_time': '2027-01-24T23:59:59.999998'},
                       {'start_time': '2026-12-25T04:49:00+00:00'},
                       {'start_time': '2026-12-25T04:49:00Z'}, {'status': 'active'},
                       {'discount_amount': '0.01'}, {'bundle': False}, {'reason': 'extension'},
                       {'was_billed': False}, {'price': '0.00010000000000000001'},
                       {'price': '0.00009999999999999999'}, {'price': '0.000100000000000000000'}):
            def fault(path, method, data):
                if path == 'subscriptioncalculator/':
                    data['objects'][0].update(change)
                    data['price'] = data['objects'][0]['price']
            self.p.fault = fault
            with self.assertRaises(Hold):
                self.execute(S)
        self.assertFalse(self.p.buys)

    def test_campaign_rollover_and_total_ceiling(self):
        with self.assertRaises(Hold):
            window(self.p.at.replace(hour=23, minute=55))
        with self.assertRaises(Hold):
            definition(S, self.p.at + timedelta(days=1))
        self.assertEqual(self.execute(S)[1], 'active')
        with patch.object(once, 'CAP', Decimal('0.00015')), self.assertRaises(Hold):
            self.execute(M)
        self.assertEqual(self.p.buys, [S])

    def test_aggregate_cap_across_restart(self):
        with patch.object(once, 'CAP', Decimal('0.00015')):
            self.assertEqual(self.execute(S)[1], 'active')
            with self.assertRaises(Hold):
                self.execute(M)
        self.assertEqual(self.p.quotes, [S])
        self.assertEqual(self.p.buys, [S])

    def test_private_pin_requires_mode_and_single_regular_file(self):
        root = self.directory / '.local/state/pycloudsigma-qa-20261225'
        root.mkdir(parents=True, mode=0o700)
        pin = root / 'qa-account.pin'
        pin.write_text(ACCOUNT + '\n')
        pin.chmod(0o600)
        self.assertEqual(manual_subscriptions.private_pin(self.directory), ACCOUNT)
        pin.chmod(0o644)
        with self.assertRaises(Hold):
            manual_subscriptions.private_pin(self.directory)
        pin.chmod(0o600)
        os.link(pin, root / 'other')
        with self.assertRaises(Hold):
            manual_subscriptions.private_pin(self.directory)
        pin.unlink()
        pin.symlink_to(root / 'other')
        with self.assertRaises(OSError):
            manual_subscriptions.private_pin(self.directory)
        self.assertFalse(self.p.calls)

    def test_scheduled_receipt_waits_for_one_independent_read(self):
        at = self.p.at
        def schedule(path, method, data):
            if method == 'POST' and path == 'subscriptions/':
                self.p.at = at
                data['objects'] = [dict(data['objects'][0], status='scheduled')]
        def advance(seconds):
            self.assertTrue((self.directory / (S + '.accepted')).exists())
            self.p.at += timedelta(seconds=seconds)
        self.p.fault = schedule
        with patch.object(once.time, 'sleep', side_effect=advance) as wait:
            self.assertEqual(self.execute(S)[1], 'active')
        wait.assert_called_once_with(305)
        self.assertEqual(self.p.calls.count(('GET', 'profile/')), 3)
        self.assertEqual(self.p.buys, [S])

    def test_inactive_after_grace_durable_hold(self):
        def pending(path, method, data):
            if path == 'subscriptions/' and method == 'POST':
                data['objects'][0]['status'] = 'inactive'
        self.p.fault = pending
        self.assertEqual(self.execute(S)[1], 'accepted-hold')
        self.assertTrue((self.directory / (S + '.accepted')).exists())
        self.p.subs[0]['status'] = 'active'
        with self.assertRaises(Hold):
            self.execute(M)
        self.assertEqual(self.p.buys, [S])

    def test_hidden_bundle_children_freeze_all_followups(self):
        self.p.proof.includes[S] = NETWORK
        def hidden(path, method, data):
            if path == 'subscriptions/' and method == 'GET' and self.p.buys:
                data.update(page(self.p.subs[:1]))
        self.p.fault = hidden
        self.assertEqual(self.execute(S)[1], 'accepted-hold')
        self.assertTrue(all(self.p.network.values()))
        for sku in SKUS:
            with self.assertRaises(Hold):
                self.execute(sku)
        self.assertEqual(self.p.buys, [S])

    def test_unexpected_allocation_without_subscription_freezes(self):
        def hidden(path, method, data):
            if path == 'subscriptions/' and method == 'POST':
                self.p.network[IP].append(dict(uuid='192.0.2.1', is_bundled=True))
        self.p.fault = hidden
        self.assertEqual(self.execute(S)[1], 'accepted-hold')
        with self.assertRaises(Hold):
            self.execute(IP)
        self.assertEqual(self.p.buys, [S])

    def test_exact_package_id_and_quantity_join(self):
        row = self.p.add(S)
        link = self.p.packages[S]['subscriptions'][0]
        for change in ({'id': '123'}, {'amount': True}, {'used_quantity': 1},
                       {'available_quantity': False}, {'opaque': 1}):
            self.p.packages[S]['subscriptions'][0] = dict(link, **change)
            self.assertEqual(self.execute(S)[0][S], 'hold')
        self.p.packages[S]['subscriptions'][0] = link
        self.assertEqual(self.execute(S)[0][S], 'reuse')
        self.assertEqual(row['id'], link['id'])
        self.assertFalse(self.p.buys)

    def test_projection_independent_review_for_all_five(self):
        from ci.subscription_plan import Review, classify, project
        isolated = {}
        for sku in SKUS:
            row = self.p.add(sku)
            isolated[sku] = (row['id'], row['uuid'], row['subscribed_object'], False)
        view = Next(('synthetic', 'fake'), ACCOUNT).read()
        review = Review(ACCOUNT, view.digest(), frozenset(SKUS), dict.fromkeys(SKUS, ()), isolated)
        self.assertEqual(classify(view, project(view), self.p.at), dict.fromkeys(SKUS, 'hold'))
        self.assertEqual(classify(view, project(view, review), self.p.at), dict.fromkeys(SKUS, 'reuse'))
        view.packages[S]['purchase_allowed'] = False
        with self.assertRaises(Hold):
            project(view, review)
        with self.assertRaises(Hold):
            project(view, Review(ACCOUNT, view.digest(), review.stock, review.includes, isolated))
        self.assertFalse(self.p.buys)

    def test_network_reverse_owner_attachment_and_bundle_evidence(self):
        for sku in NETWORK:
            self.p.add(sku)
            alloc = self.p.network[sku][0]
            for change in ({'owner': {'uuid': str(UUID(int=201))}}, {'subscription': {'id': '42'}},
                           {'is_bundled': True}, {'grantees': ['other']},
                           {'server': 'busy'} if sku == IP else {'servers': ['busy']}):
                self.p.network[sku][0] = dict(alloc, **change)
                self.assertEqual(self.execute(sku)[0][sku], 'hold')
            self.p.network[sku][0] = alloc
            self.assertEqual(self.execute(sku)[0][sku], 'reuse')
        self.assertFalse(self.p.quotes or self.p.buys)

    def test_unzoned_grant_only_with_journal_binding(self):
        def echo(path, method, data):
            if path == 'subscriptions/' and method == 'POST':
                for key in ('start_time', 'end_time'):
                    data['objects'][0][key] = data['objects'][0][key][:-1]
        self.p.fault = echo
        self.assertEqual(self.execute(S)[1], 'active')
        self.assertEqual(self.execute(S)[0][S], 'reuse')
        self.p.subs[0]['start_time'] = '2026-12-25T00:00:00'
        with self.assertRaises(Hold):
            self.execute(M)
        self.assertEqual(self.p.buys, [S])

    def test_read_only_reconciliation_never_adopts_or_replays(self):
        def delay(path, method, data):
            if method == 'POST' and path == 'subscriptions/':
                data['objects'][0]['status'] = 'scheduled'
        self.p.fault = delay
        self.assertEqual(self.execute(M)[1], 'accepted-hold')
        markers = {p: p.read_bytes() for p in self.directory.iterdir()}
        api = Next(('synthetic', 'fake'), ACCOUNT)
        self.assertEqual(once.reconcile(api, self.directory), (M, 'pending-hold'))
        self.p.subs[0]['status'] = 'active'
        self.assertEqual(once.reconcile(api, self.directory), (M, 'matched-row-only-hold'))
        self.assertEqual(markers, {p: p.read_bytes() for p in self.directory.iterdir()})
        with self.assertRaises(Hold):
            self.execute(L)
        self.assertEqual(self.p.buys, [M])
        self.assertEqual(self.p.quotes, [M])

    def test_unknown_existing_inclusions_block_standalone(self):
        for sku in ROUTERS.values():
            self.p.add(sku)
        del self.p.proof.includes[M]
        with self.assertRaises(Hold):
            self.execute(IP)
        self.p.proof.includes[M] = (VLAN,)
        with self.assertRaises(Hold):
            self.execute(VLAN)
        self.assertFalse(self.p.buys)

    def test_projected_serial_campaign_and_restart(self):
        from ci.subscription_plan import Review, project
        def reviewed(view):
            # Independent synthetic custodian, not derived from the returned view.
            isolated = {r['resource']: (r['id'], r['uuid'], r['subscribed_object'], False)
                        for r in self.p.subs}
            review = Review(ACCOUNT, view.digest(), frozenset(set(SKUS) - isolated.keys()),
                            dict.fromkeys(SKUS, ()), isolated)
            return project(view, review)
        for expected in ('active', 'inventory'):
            for sku in SKUS:
                api = Next(('synthetic', 'fake'), ACCOUNT)
                result = once.run(api, reviewed, self.directory, sku=sku,
                                  ceiling=PRICE[sku], approve=fingerprint)
                self.assertEqual(result[1], expected)
        self.assertEqual(self.p.buys, list(SKUS))
        self.assertEqual(self.p.balance, Decimal('93.1247'))

    def test_prepared_send_rechecks_expired_permit(self):
        original = once.Permit.consume
        def delay(permit, account, sku):
            result = original(permit, account, sku)
            self.p.at += timedelta(seconds=90)
            return result
        with patch.object(once.Permit, 'consume', delay):
            self.assertEqual(self.execute(S)[1], 'ambiguous')
        self.assertFalse(self.p.buys)
        with self.assertRaises(Hold):
            self.execute(S)

    def test_receipt_unreviewed_bundle_flag_cannot_confirm(self):
        def change(path, method, data):
            if path == 'subscriptions/' and method == 'POST':
                data['objects'][0]['bundle'] = True
        self.p.fault = change
        self.assertEqual(self.execute(S)[1], 'accepted-hold')
        self.assertFalse((self.directory / (S + '.active')).exists())
        with self.assertRaises(Hold):
            self.execute(M)
        self.assertEqual(self.p.buys, [S])


class OperatorQA(unittest.TestCase):
    """Independent fake custodian; never grant authority based on a provider login."""

    def setUp(self):
        from ci import subscription_operator as operator
        self.operator = operator
        self.p = Provider()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.journal = self.root / 'orders'
        self.journal.mkdir(mode=0o700)
        for guard in (patch.object(once, 'now', side_effect=lambda: self.p.at),
                      patch('requests.adapters.HTTPAdapter.send', side_effect=self.p.send),
                      patch('ci.subscription_sdk.manual')):
            guard.start()
            self.addCleanup(guard.stop)

    def api(self):
        return Next(('synthetic', 'fake'), ACCOUNT)

    def lease(self, sku):
        view = self.api().read()
        issued = int(self.p.at.timestamp())
        audited = {r['resource']: [r['id'], r['uuid'], r['subscribed_object'], False]
                   for r in self.p.subs if r['resource'] in SKUS and r['status'] != 'expired'}
        return dict(account=ACCOUNT, origin=BASE, sku=sku, day='2026-12-25', last='2027-01-24',
                    price=str(Decimal(PRICE[sku]).normalize()) if sku != VLAN else '5',
                    cap='6.8753', inventory=view.digest(), issued=issued, until=issued + 300,
                    exclusive=True, network_after_grants=True, renew=False, quantity=1,
                    scope='next:one-unbundled-unit:hold-on-any-extra-allocation', stock=[sku],
                    isolated=audited, includes={key: [] for key in (*audited, sku)})

    def order(self, sku, lease, confirm=fingerprint):
        fetch = lease if callable(lease) else lambda: copy.deepcopy(lease)
        return self.operator.approved_step(self.api(), self.journal, sku, confirm=confirm, reserve=fetch)

    def test_operator_serial_and_rerun(self):
        for sku in SKUS:
            lease = self.lease(sku)
            with once.locked(self.root) as fd:
                once.record(fd, sku + '.reservation', lease)
            def read():
                return self.operator.reservation(self.root, ACCOUNT, sku)
            self.assertEqual(self.order(sku, read)[1], 'active')
            intent = json.loads((self.journal / (sku + '.intent')).read_text())
            self.assertEqual(intent['review'], fingerprint(lease))
            self.assertFalse(intent['request']['auto_renew'])
            with self.assertRaises(Hold):
                self.order(sku, read)
        self.assertEqual(self.p.buys, list(SKUS))
        self.assertEqual(self.p.quotes, list(SKUS))
        self.assertEqual(self.p.balance, Decimal('93.1247'))

    def test_operator_reuses_instead_of_buying(self):
        for sku in (S, L, IP, VLAN):
            self.p.add(sku)['auto_renew'] = True
        self.assertEqual(self.order(M, self.lease(M))[0], dict.fromkeys(SKUS, 'reuse'))
        self.assertEqual(self.p.buys, [M])
        self.assertTrue(all(row['auto_renew'] for row in self.p.subs[:-1]))
        for sku in SKUS:
            with self.assertRaises(Hold):
                self.order(sku, self.lease(sku))
        self.assertEqual(self.p.quotes, [M])

    def test_operator_reservation_required_before_creds(self):
        from ci.subscription_campaign import CAMPAIGN
        path = self.root / CAMPAIGN.pin_directory
        path.mkdir(mode=0o700, parents=True)
        pin = path / 'qa-account.pin'
        pin.write_text(ACCOUNT)
        pin.chmod(0o600)
        with patch('resource.setrlimit'), patch('signal.alarm'), patch('logging.disable'), \
             patch('pwd.getpwuid') as user, patch('builtins.input', return_value='NEXT'), \
             patch('getpass.getpass', side_effect=[ACCOUNT]) as private:
            user.return_value.pw_dir = str(self.root)
            with self.assertRaises(FileNotFoundError):
                manual_subscriptions.main(['purchase', S])
            self.assertEqual(private.call_count, 1)
        self.assertFalse(self.p.calls)

    def test_operator_read_only_view(self):
        from ci.subscription_campaign import CAMPAIGN
        path = self.root / CAMPAIGN.pin_directory
        path.mkdir(mode=0o700, parents=True)
        pin = path / 'qa-account.pin'
        pin.write_text(ACCOUNT)
        pin.chmod(0o600)
        (self.root / '.next-subscription-qa').mkdir(mode=0o700)
        with patch('resource.setrlimit'), patch('signal.alarm'), patch('logging.disable'), \
             patch('pwd.getpwuid') as user, patch('builtins.input', return_value='NEXT'), \
             patch('getpass.getpass', side_effect=[ACCOUNT, 'synthetic', 'fake']), patch('builtins.print'):
            user.return_value.pw_dir = str(self.root)
            self.assertEqual(manual_subscriptions.main(['reserve-view', S]), 0)
        self.assertEqual(len(self.p.calls), 8)
        self.assertTrue(all(method == 'GET' for method, path in self.p.calls))
        self.assertEqual(list((self.root / '.next-subscription-qa').iterdir()), [])

    def test_operator_reservation_inputs(self):
        data = self.lease(S)
        start = data['issued']
        for change in (dict(issued=start + 1), dict(issued=start - 301), dict(until=start),
                       dict(until=start + 301), dict(until=str(start + 60)), dict(day='2026-12-24'),
                       dict(last='2027-01-25'), dict(quantity=True), dict(renew=0), dict(price='1'),
                       dict(origin=BASE + 'other'), dict(account=str(UUID(int=202))), dict(cap='10'),
                       dict(sku=M), dict(network_after_grants=False), dict(stock=[]), dict(stock=[M]),
                       dict(includes={}), dict(includes={S: [IP]}), dict(isolated={S: []}),
                       dict(scope='all'), dict(exclusive=False), dict(extra=True)):
            with self.subTest(change=change), self.assertRaises(Hold):
                self.order(S, dict(data, **change))
        self.assertFalse(self.p.quotes or self.p.buys or list(self.journal.iterdir()))

    def test_operator_reservation_file_controls(self):
        data = self.lease(S)
        path = self.root / (S + '.reservation')
        read = lambda: self.operator.reservation(self.root, ACCOUNT, S)  # noqa: E731
        path.write_text(json.dumps(data))
        path.chmod(0o644)
        with self.assertRaises(Hold):
            read()
        path.chmod(0o600)
        self.assertEqual(read(), data)
        for raw in ('{"renew":true,' + json.dumps(data)[1:], '{"id":NaN}', '{"id":1e9999}', '[]'):
            path.write_text(raw)
            with self.assertRaises(Hold):
                read()
        path.write_text(json.dumps(data))
        alias = self.root / 'other'
        os.link(path, alias)
        with self.assertRaises(Hold):
            read()
        path.unlink()
        path.symlink_to(alias)
        with self.assertRaises(OSError):
            read()
        self.assertFalse(self.p.quotes or self.p.buys)

    def test_operator_unaudited_grant_or_drift(self):
        self.p.add(M)
        lease = self.lease(S)
        lease['isolated'][M][0] = '42'
        with self.assertRaises(Hold):
            self.order(S, lease)
        lease = self.lease(S)
        self.p.balance += 1
        with self.assertRaises(Hold):
            self.order(S, lease)
        self.assertFalse(self.p.quotes or self.p.buys)

    def test_operator_no_premature_network_or_extra_charge(self):
        for sku in NETWORK:
            self.assertEqual(self.order(sku, self.lease(sku))[1], 'inventory')
        self.p.packages[S]['purchase_allowed'] = False
        with self.assertRaises(Hold):
            self.order(S, self.lease(S))
        self.assertFalse(self.p.quotes or self.p.buys)

    def test_operator_confirmation_refusal(self):
        with self.assertRaises(Hold):
            self.order(S, self.lease(S), lambda intent: 'stale')
        self.assertEqual(self.p.quotes, [S])
        self.assertFalse(self.p.buys or list(self.journal.iterdir()))

    def test_operator_lease_changed_at_second_snapshot(self):
        lease = self.lease(S)
        def change(intent):
            lease['until'] -= 1
            return fingerprint(intent)
        with self.assertRaises(Hold):
            self.order(S, lease, change)
        self.assertFalse(self.p.buys or list(self.journal.iterdir()))

    def test_operator_lease_expires_at_wire(self):
        lease = self.lease(S)
        lease['until'] = lease['issued'] + 10
        consume = once.Permit.consume
        def expire(permit, account, sku):
            result = consume(permit, account, sku)
            self.p.at += timedelta(seconds=10)
            return result
        with patch.object(once.Permit, 'consume', expire):
            self.assertEqual(self.order(S, lease)[1], 'ambiguous')
        self.assertTrue((self.journal / (S + '.intent')).is_file())
        with self.assertRaises(Hold):
            self.order(M, self.lease(M))
        self.assertFalse(self.p.buys)

    def test_operator_hidden_network_delta_holds(self):
        def add_hidden(path, method, data):
            if path == 'subscriptions/' and method == 'POST':
                self.p.network[IP].append(dict(uuid='8.8.8.8', is_bundled=True))
        self.p.fault = add_hidden
        self.assertEqual(self.order(S, self.lease(S))[1], 'accepted-hold')
        with self.assertRaises(Hold):
            self.order(M, self.lease(M))
        self.assertEqual(self.p.buys, [S])

    def test_operator_lost_acceptance_never_resends(self):
        def lose(path, method, data):
            if path == 'subscriptions/' and method == 'POST':
                raise TimeoutError()
        self.p.fault = lose
        self.assertEqual(self.order(S, self.lease(S))[1], 'ambiguous')
        self.assertEqual(once.reconcile(self.api(), self.journal), (S, 'ambiguous-hold'))
        with self.assertRaises(Hold):
            self.order(M, self.lease(M))
        self.assertEqual(self.p.buys, [S])

    def test_operator_cli_confirmed_one_order(self):
        from ci.subscription_campaign import CAMPAIGN
        path = self.root / CAMPAIGN.pin_directory
        path.mkdir(mode=0o700, parents=True)
        pin = path / 'qa-account.pin'
        pin.write_text(ACCOUNT)
        pin.chmod(0o600)
        orders = self.root / '.next-subscription-qa'
        orders.mkdir(mode=0o700)
        with once.locked(path) as fd:
            once.record(fd, S + '.reservation', self.lease(S))
        approvals = ['NEXT']
        def prompt(*values):
            if values[0] == 'Exact account, inventory, quote and request digest:':
                approvals.append(values[1])
        with patch('resource.setrlimit'), patch('signal.alarm'), patch('logging.disable'), \
             patch('pwd.getpwuid') as user, patch('builtins.input', side_effect=lambda _: approvals.pop(0)), \
             patch('getpass.getpass', side_effect=[ACCOUNT, 'synthetic', 'fake']), \
             patch('builtins.print', side_effect=prompt):
            user.return_value.pw_dir = str(self.root)
            self.assertEqual(manual_subscriptions.main(['purchase', S]), 0)
        self.assertEqual(self.p.buys, [S])
        self.assertEqual(self.p.quotes, [S])
        self.assertEqual(self.p.calls.count(('GET', 'profile/')), 4)
        self.assertEqual(self.p.calls.count(('POST', 'subscriptions/')), 1)
        self.assertTrue((orders / (S + '.active')).is_file())

    def located(self, location, *, uri=None, extra=False):
        def reply(request, **kwargs):
            response = self.p.send(request, **kwargs)
            if (request.method, request.url) != ('POST', BASE + 'subscriptions/'):
                return response
            data = json.loads(response.raw.read())
            row, = data['objects']
            expected = '/api/2.0/subscriptions/' + row['id'] + '/'
            row['resource_uri'] = expected if uri is None else uri
            body = json.dumps(data).encode()
            response.headers['Content-Length'] = str(len(body))
            if location:
                response.headers['Location'] = location(expected)
            response.raw = HTTPResponse(body=BytesIO(body), headers=response.headers, preload_content=False)
            if extra:
                response.raw.headers.add('Location', expected)
            return response
        return patch('requests.adapters.HTTPAdapter.send', side_effect=reply)

    def test_operator_exact_receipt_path(self):
        for sku, origin in ((S, ''), (M, 'https://next.cloudsigma.com')):
            with self.located(lambda path: origin + path):
                self.assertEqual(self.order(sku, self.lease(sku))[1], 'active')
        self.assertEqual(self.p.buys, [S, M])
        self.assertFalse(any(path.startswith('subscriptions/') and path != 'subscriptions/'
                             for method, path in self.p.calls))

    def test_operator_foreign_or_duplicate_location_never_followed(self):
        for i, (loc, uri, extra) in enumerate(((lambda path: 'https://other.invalid' + path, None, False),
                                               (lambda path: path + '?next=1', None, False),
                                               (lambda path: path, None, True),
                                               (lambda path: path, '/api/2.0/subscriptions/17/', False),
                                               (None, 'https://other.invalid/', False))):
            self.p = Provider()
            self.journal = self.root / str(i)
            self.journal.mkdir(mode=0o700)
            with self.subTest(case=i), self.located(loc, uri=uri, extra=extra):
                self.assertEqual(self.order(S, self.lease(S))[1], 'ambiguous')
                self.assertTrue((self.journal / (S + '.intent')).is_file())
                with self.assertRaises(Hold):
                    self.order(M, self.lease(M))
            self.assertEqual(self.p.buys, [S])
            self.assertFalse(any(path.startswith('subscriptions/') and path != 'subscriptions/'
                                 for method, path in self.p.calls))

    def test_operator_delegated_profile_or_uri_mismatch(self):
        for change in (dict(is_impersonate=True), dict(is_delegated=True), dict(acting_as='other')):
            def delegated(path, method, data):
                if path == 'profile/':
                    data.update(change)
            self.p.fault = delegated
            with self.assertRaises(Hold):
                self.api().read()
        self.p.fault = None
        self.p.add(M)['resource_uri'] = '/api/2.0/subscriptions/7/'
        with self.assertRaises(Hold):
            self.api().read()
        self.assertFalse(self.p.quotes or self.p.buys)

    def test_operator_no_vmware_or_pool_occupancy(self):
        self.p.add(IP)
        self.p.add(VLAN)
        for sku, key, value in ((IP, 'vmware_server', 'busy'), (VLAN, 'allocation_pools', ['shared']),
                                (VLAN, 'server', 'busy'), (IP, 'servers', ['busy'])):
            item, = self.p.network[sku]
            original = dict(item)
            item[key] = value
            with self.assertRaises(Hold):
                self.order(S, self.lease(S))
            self.p.network[sku] = [original]
        self.assertFalse(self.p.quotes or self.p.buys)


class CatalogueQA(unittest.TestCase):
    def test_reviewed_compute_storage_and_bandwidth_do_not_grant_network(self):
        from ci.subscription_plan import View, classify
        p = Provider()
        baseline = ('intel_cpu', 'intel_mem', 'obj_nvme', 'obj_traffic', 'bandwidth_50')
        rows = {i: dict(p.line(S), id=str(i), uuid=str(UUID(int=i)), resource=key,
                        subscribed_object=None) for i, key in enumerate(baseline, 1)}
        view = View(ACCOUNT, p.packages, rows, p.network, [], '100', {})
        self.assertEqual(classify(view, Evidence(), p.at), dict.fromkeys(SKUS, 'missing'))
        self.assertFalse(Evidence().sale or Evidence().slots or Evidence().includes)
        for i in rows:
            original = rows[i]
            for change in ({'resource': original['resource'] + '_extra'}, {'resource': 'bandwidth_500'},
                           {'resource': 'vrouter_basic'}, {'resource': 'vlan_ecx'},
                           {'status': 'inactive'}, {'subscribed_object': 'other'},
                           {'descendants': ['pending']}):
                rows[i] = dict(original, **change)
                with self.subTest(i=i, change=change), self.assertRaises(Hold):
                    classify(view, Evidence(), p.at)
            rows[i] = original

    def test_non_target_plan_does_not_hide_bundled_allocations(self):
        from ci.subscription_operator import candidates
        from ci.subscription_plan import View, classify
        p = Provider()
        rows = {1: dict(p.line(S), id='1', uuid=str(UUID(int=1)), resource='bandwidth_50',
                        subscribed_object=None)}
        view = View(ACCOUNT, p.packages, rows, p.network, [], '100', {})
        for sku in (IP, VLAN):
            p.network[sku].append(dict(uuid='synthetic', is_bundled=True))
            self.assertEqual(classify(view, Evidence(), p.at)[sku], 'hold')
            with self.assertRaises(Hold):
                candidates(view)
            p.network[sku].clear()
        p.packages[S]['subscriptions'].append({'id': '2'})
        self.assertEqual(classify(view, Evidence(), p.at)[S], 'hold')
        with self.assertRaises(Hold):
            candidates(view)


class GrantObservationQA(unittest.TestCase):
    """Pure observations only: these tests never call the SDK or provider."""
    @staticmethod
    def package_link(ident=817, **changes):
        link = dict(id=ident, resource='vrouter_basic_s', auto_renew=False,
                    usable=True, policy_bound=True, bind_on_create=True,
                    unavailable_reason='', offering='basic_s', features={},
                    control_policy={}, bandwidth={}, resource_profile={}, limits={},
                    amount=1, used_quantity=0, available_quantity=1,
                    end_time='2027-01-25T23:59:59.999Z')
        link.update(changes)
        return link

    @staticmethod
    def network_pair(kind='ip', owner=ACCOUNT, ident=None):
        ident = ident or ('192.0.2.10' if kind == 'ip' else str(UUID(int=822)))
        prefix = 'ips' if kind == 'ip' else 'vlans'
        owner_row = {'resource_uri': '/api/2.0/user/' + owner + '/', 'uuid': owner}
        summary = {'owner': owner_row, 'resource_uri': f'/api/2.0/{prefix}/{ident}/',
                   'uuid': ident}
        if kind == 'ip':
            summary.update(alias_attachment_count=0, alias_servers=[], server=None,
                           virtual_router=None, vmware_server=None)
            detail = dict(summary, allocation_pools=[{'id': 'pool-synthetic',
                           'name': 'synthetic pool', 'description': ''}],
                          grantees=[], is_bundled=True, meta={}, permissions=[],
                          subscription={'id': 923, 'resource_uri':
                                        '/api/2.0/subscriptions/923/'}, tags=[],
                          gateway='192.0.2.1', nameservers=[], netmask=24)
        else:
            summary['virtual_routers'] = []
            detail = dict(summary, allocation_pools=[{'id': 'pool-synthetic',
                           'name': 'synthetic pool', 'description': ''}],
                          grantees=[], is_bundled=True, meta={}, permissions=[],
                          subscription={'id': 924, 'resource_uri':
                                        '/api/2.0/subscriptions/924/'}, tags=[],
                          bottom_vlan_tag=None, servers=[])
        return summary, detail

    def test_active_17_field_slot_exact_integer_join_and_quantity(self):
        from ci.subscription_observation import package_slot
        link = self.package_link()
        self.assertEqual(len(link), 17)
        self.assertEqual(package_slot(link, 817, status='active', expected_resource='vrouter_basic_s'),
                         'active-usable-observed')
        self.assertEqual(package_slot(dict(link, id=True), 1, status='active'), 'hold-id-join')
        self.assertEqual(package_slot(dict(link, amount=True), 817, status='active'), 'hold-quantity')
        self.assertEqual(package_slot(dict(link, available_quantity=2), 817),
                         'hold-status-unknown')
        self.assertEqual(package_slot(dict(link, available_quantity=2), 817, status='active'),
                         'hold-quantity-inconsistent')
        self.assertEqual(package_slot(dict(link, extra=0), 817, status='active'), 'hold-malformed')
        self.assertEqual(package_slot(dict(link, resource='vrouter_basic_m'), 817,
                                      status='active', expected_resource='vrouter_basic_s'),
                         'hold-resource-mismatch')
        self.assertEqual(package_slot(dict(link, usable=False, unavailable_reason='busy'), 817,
                                      status='active'), 'hold-unusable-or-unavailable')
        unknown_shape = dict(link)
        del unknown_shape['features']
        unknown_shape['undocumented'] = {}
        self.assertEqual(len(unknown_shape), 17)
        self.assertEqual(package_slot(unknown_shape, 817, status='active'), 'hold-malformed')
        self.assertEqual(package_slot(link, 817), 'hold-status-unknown')
        self.assertEqual(package_slot(link, 817, status='active',
                                      expected_end='2027-01-25T23:59:59.999999Z'),
                         'active-usable-observed')
        self.assertEqual(package_slot(link, 817, status='active',
                                      expected_end='2027-01-25T23:59:58.999999Z'),
                         'hold-expiry-mismatch')

    def test_inactive_free_link_is_not_a_purchase_gap(self):
        from ci.subscription_observation import package_slot
        link = self.package_link(818)
        self.assertEqual(package_slot(link, 818, status='inactive', expected_resource='vrouter_basic_s'),
                         'hold-inactive-free-link-do-not-buy')
        self.assertEqual(package_slot(link, 818, status='scheduled', expected_resource='vrouter_basic_s'),
                         'hold-inactive-free-link-do-not-buy')
        self.assertEqual(package_slot(link, 818, status='expired', expected_resource='vrouter_basic_s'),
                         'expired-observed-not-order-authority')
        self.assertEqual(package_slot(link, 818, status='mystery', expected_resource='vrouter_basic_s'),
                         'hold-status-unknown')

    def test_network_summary_needs_detail_and_bundled_child_pool_is_no_buy(self):
        from ci.subscription_observation import classify_inventory, network_detail
        summary, detail = self.network_pair('ip')
        self.assertEqual(classify_inventory(network_rows=[summary], expected_owner=ACCOUNT)['network'],
                         ('detail-required',))
        self.assertEqual(network_detail(detail, ACCOUNT, kind='ip', summary=summary,
                                        child_detail='not-found'),
                         'bundled-observed-no-standalone-inference')
        self.assertEqual(network_detail(detail, str(UUID(int=201)), kind='ip', summary=summary),
                         'hold-summary-identity')
        self.assertEqual(network_detail(dict(detail, is_bundled='yes'), ACCOUNT, kind='ip',
                                        summary=summary),
                         'hold-bundle-unknown')
        self.assertEqual(network_detail(dict(detail, grantees=None), ACCOUNT, kind='ip',
                                        summary=summary),
                         'hold-grantee-or-unknown')
        self.assertEqual(network_detail(dict(detail, alias_servers=['attached']), ACCOUNT,
                                        kind='ip', summary=summary), 'hold-detail-identity')
        self.assertEqual(network_detail(dict(detail, virtual_router='occupied'), ACCOUNT,
                                        kind='ip', summary=summary), 'hold-detail-identity')
        other_summary, other_detail = self.network_pair('ip', ident='192.0.2.11')
        self.assertEqual(network_detail(other_detail, ACCOUNT, kind='ip', summary=summary),
                         'hold-detail-identity')
        vlan_summary, vlan_detail = self.network_pair('vlan')
        self.assertEqual(network_detail(vlan_detail, ACCOUNT, kind='vlan', summary=vlan_summary,
                                        child_detail='not-found'),
                         'bundled-observed-no-standalone-inference')
        self.assertNotIn('servers', summary)
        self.assertNotIn('server', vlan_summary)

    def test_no_visible_match_never_means_permission_to_order(self):
        from ci.subscription_observation import classify_inventory
        result = classify_inventory()
        self.assertEqual(result, {'package': 'no-visible-match', 'network': (),
                                  'decision': 'observation-only-no-order-authority'})
        summary, _ = self.network_pair('ip')
        duplicate = classify_inventory(package_links=[{}, {}], network_rows=[summary, summary],
                                       expected_owner=ACCOUNT)
        self.assertEqual(duplicate['package'], 'hold-duplicate-links')
        self.assertEqual(duplicate['network'], ('detail-required', 'hold-duplicate'))
        self.assertEqual(duplicate['decision'], 'observation-only-no-order-authority')

    def test_pool_child_unknown_and_occupied_are_conservative(self):
        from ci.subscription_observation import network_detail
        summary, base = self.network_pair('vlan')
        self.assertEqual(network_detail(dict(base, allocation_pools=None), ACCOUNT, kind='vlan',
                                        summary=summary),
                         'hold-pool-unknown')
        self.assertEqual(network_detail(dict(base, allocation_pools=[{'id': 'p', 'name': 'n'}]),
                                        ACCOUNT, kind='vlan', summary=summary), 'hold-pool-malformed')
        self.assertEqual(network_detail(dict(base, servers=['occupied']), ACCOUNT, kind='vlan',
                                        summary=summary),
                         'hold-attached-or-unknown')
        self.assertEqual(network_detail(base, ACCOUNT, kind='vlan', summary=summary,
                                        child_detail='unrecognized'),
                         'hold-child-state-unknown')
        self.assertEqual(network_detail(base, ACCOUNT, kind='vlan', summary=summary,
                                        visible_ids={924}), 'hold-child-visible-or-duplicate')
        self.assertEqual(network_detail(dict(base, is_bundled=False), ACCOUNT, kind='vlan',
                                        summary=summary), 'unbundled-observed-not-authorizing')
        self.assertEqual(network_detail(base, ACCOUNT, kind='vlan', summary=summary),
                         'bundled-observed-no-standalone-inference')

    def test_verified_package_flags_and_mapping_are_required(self):
        from ci.subscription_observation import package_slot
        link = self.package_link()
        for change in ({'usable': False}, {'policy_bound': False},
                       {'bind_on_create': False}, {'unavailable_reason': 'busy'},
                       {'offering': 'basic_m'}):
            self.assertNotEqual(package_slot(dict(link, **change), 817, status='active',
                                             expected_resource='vrouter_basic_s'),
                                'active-usable-observed')

    def test_verified_ipv4_and_vlan_shapes_and_pool_description(self):
        from ci.subscription_observation import network_detail
        ip_summary, ip_detail = self.network_pair('ip')
        vlan_summary, vlan_detail = self.network_pair('vlan')
        self.assertEqual(network_detail(ip_detail, ACCOUNT, kind='ip', summary=ip_summary),
                         'bundled-observed-no-standalone-inference')
        self.assertEqual(network_detail(vlan_detail, ACCOUNT, kind='vlan', summary=vlan_summary),
                         'bundled-observed-no-standalone-inference')
        wrong = dict(ip_detail)
        wrong.pop('server')
        wrong['servers'] = []
        self.assertEqual(network_detail(wrong, ACCOUNT, kind='ip', summary=ip_summary),
                         'hold-malformed')

    def test_ip_address_and_vlan_uuid_identifiers_are_distinct(self):
        from ci.subscription_observation import classify_inventory
        ip_summary, _ = self.network_pair('ip')
        vlan_summary, _ = self.network_pair('vlan')
        self.assertEqual(classify_inventory(network_rows=[ip_summary, vlan_summary],
                                            expected_owner=ACCOUNT)['network'],
                         ('detail-required', 'detail-required'))
        bad = dict(ip_summary, uuid=str(UUID(int=829)))
        self.assertEqual(classify_inventory(network_rows=[bad], expected_owner=ACCOUNT)['network'],
                         ('hold-malformed',))

    def test_unknown_sku_and_replaced_field_are_not_usable(self):
        from ci.subscription_observation import package_slot
        unknown = self.package_link(resource='unexpected', offering='unexpected')
        self.assertEqual(package_slot(unknown, 817, status='active'), 'hold-resource-unknown')
        changed = self.package_link()
        changed['replacement'] = changed.pop('features')
        self.assertEqual(package_slot(changed, 817, status='active'), 'hold-malformed')

    def test_canonical_identifiers_not_just_matching_uri(self):
        from ci.subscription_observation import network_detail
        for kind, key in (('ip', '2001:db8::1'), ('vlan', 'not-a-uuid'),
                          ('vlan', str(UUID(int=0)))):
            summary, detail = self.network_pair(kind)
            path = '/api/2.0/' + kind + 's/' + key + '/'
            for row in (summary, detail):
                row.update(uuid=key, resource_uri=path)
            self.assertEqual(network_detail(detail, ACCOUNT, kind=kind, summary=summary),
                             'hold-summary-identity')

    def test_absolute_and_relative_uri_aliases_do_not_duplicate_capacity(self):
        from ci.subscription_observation import classify_inventory
        summary, _ = self.network_pair('ip')
        alternate = dict(summary, resource_uri='https://next.cloudsigma.com' + summary['resource_uri'])
        result = classify_inventory(network_rows=[summary, alternate], expected_owner=ACCOUNT)
        self.assertEqual(result['network'], ('detail-required', 'hold-duplicate'))
