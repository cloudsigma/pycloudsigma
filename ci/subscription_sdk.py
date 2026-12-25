"""Restrict installed SDK operations to fixed NEXT routes and one Basic send."""
import ipaddress
import json
import math
import os
import sys
from urllib.parse import urlencode

import requests
from cloudsigma.resource import Balance, IP, Profile, SubscriptionCalculator, Subscriptions, VLAN
from cloudsigma.virtual_router import VirtualRouter

from ci.subscription_plan import BASE, Hold, View, catalogue, definition, fingerprint, instant, money, need, number, uid

TIMEOUT = (4, 10)
LIMIT = 2 * 1024 * 1024


def manual():
    need(sys.flags.isolated and sys.flags.dont_write_bytecode and not sys.flags.optimize)
    need(set(os.environ) <= {'LANG', 'LC_CTYPE', 'TERM', 'PATH', 'CLOUDSIGMA_CONFIG'}
         and os.environ.get('CLOUDSIGMA_CONFIG') == os.devnull)
    need(all(os.isatty(n) and os.tcgetpgrp(n) == os.getpgrp() for n in range(3)))
    need(len({os.ttyname(n) for n in range(3)}) == 1)


def unique(pairs):
    result = dict(pairs)
    need(len(result) == len(pairs))
    for key, value in result.items():
        marker = key.strip().casefold()
        need(marker not in {'error', 'errors', 'error_type', 'error_point', 'error_message',
                            'failure', 'exception', 'partial', 'truncated', 'unsupported', 'traceback'})
        if marker in ('success', 'supported'):
            need(value is True)
        if marker == 'status':
            need(value not in ('error', 'failed', 'failure', 'unsupported'))
    return result


def strict(text):
    def invalid(_):
        raise Hold()
    def finite(token):
        value = float(token)
        need(math.isfinite(value))
        return value
    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid, parse_float=finite)


def subscription_uri(row):
    """The provider uses the decimal subscription ID here, never the UUID."""
    key = number(row['id'])
    relative = f'/api/2.0/subscriptions/{key}/'
    absolute = BASE + f'subscriptions/{key}/'
    if 'resource_uri' in row:
        need(row['resource_uri'] in (relative, absolute))
    return relative, absolute


class SingleSend(requests.Session):
    def __init__(self, auth, path, body, status, fresh=None):
        super().__init__()
        self.trust_env = False
        self.headers.update({'Accept-Encoding': 'identity', 'Cache-Control': 'no-cache'})
        self.url = BASE + path
        self.auth_header = requests.Request('GET', self.url, auth=auth).prepare().headers['Authorization']
        self.body, self.status, self.fresh = body, status, fresh
        self.used = False

    def send(self, request, **options):
        need(not self.used and request.url == self.url and not self.trust_env)
        need(request.method == ('POST' if self.body else 'GET'))
        if self.body:
            need(request.body == json.dumps({'objects': [self.body]}))
        else:
            need(request.body is None)
        need(request.headers['Authorization'] == self.auth_header and 'Cookie' not in request.headers
             and 'Host' not in request.headers and request.headers['Content-Type'] == 'application/json')
        need(options['allow_redirects'] is False and options['verify'] is True
             and not options.get('cert') and not options.get('proxies') and options['timeout'] == TIMEOUT)
        adapter = self.get_adapter(self.url)
        need(adapter.max_retries.total == 0)
        manual()
        if self.url == BASE + 'subscriptions/' and self.body:
            need(self.fresh is not None)
            self.fresh()
        self.used = True
        # Do not run Session hooks, prepare redirects, extract cookies or challenge again.
        with adapter.send(request, stream=True, verify=True, proxies={}, timeout=TIMEOUT) as response:
            h = response.headers
            need(response.status_code == self.status and not any(key in h for key in (
                'Content-Location', 'Set-Cookie', 'Retry-After', 'Content-Range', 'WWW-Authenticate',
                'Proxy-Authenticate', 'Refresh', 'Trailer')))
            locations = response.raw.headers.getlist('Location')
            if 'Location' in h or locations:
                need(self.url == BASE + 'subscriptions/' and request.method == 'POST'
                     and self.status == 201 and locations == [h['Location']])
            need(h['Content-Type'].partition(';')[0].strip().lower() == 'application/json'
                 and h.get('Content-Encoding', 'identity').lower() == 'identity')
            need(all(int(h.get(key, '1')) > 0 for key in ('X-RateLimit-Remaining', 'RateLimit-Remaining')))
            for key in ('Content-Type', 'Content-Encoding', 'Content-Length', 'Transfer-Encoding'):
                need(len(response.raw.headers.getlist(key)) <= 1)
            data = response.raw.read(LIMIT + 1, decode_content=False)
            need(0 < len(data) <= LIMIT)
            need(('Transfer-Encoding' not in h and h.get('Content-Length') == str(len(data)))
                 or ('Content-Length' not in h and h.get('Transfer-Encoding') == 'chunked'))
            root = strict(data.decode('utf-8'))
            need(type(root) is dict)
            if self.status == 201 and self.url == BASE + 'subscriptions/':
                row, = root['objects']
                allowed = subscription_uri(row)
                if locations:
                    need('resource_uri' in row and locations[0] in allowed)
            if self.url in (BASE + 'profile/', BASE + 'balance/'):
                need('objects' not in root)
            response.encoding = 'utf-8'
            response._content, response._content_consumed = data, True
            return response


def pages(fetch, *, ips=False):
    rows, seen, total = [], set(), None
    for _ in range(10):
        page = fetch(len(rows))
        need(set(page) <= {'meta', 'objects', 'price'})
        batch, meta = page['objects'], page['meta']
        # Offset paging only. Never accept or follow a supplied continuation URL.
        need(set(meta) <= {'limit', 'offset', 'total_count', 'next', 'previous'}
             and meta.get('next') is None and meta.get('previous') is None)
        need(all(type(meta[k]) is int for k in ('limit', 'offset', 'total_count')))
        if total is None:
            total = meta['total_count']
        need(0 <= total <= 1000 and total == meta['total_count'] and meta['offset'] == len(rows))
        need(meta['limit'] == 100 and type(batch) is list and len(batch) == min(100, total - len(rows)))
        for item in batch:
            key = item['uuid']
            if ips:
                need(str(ipaddress.IPv4Address(key)) == key)
            else:
                uid(key)
            need(key not in seen)
            seen.add(key)
            rows.append(item)
        if len(rows) == total:
            return rows
    raise Hold()


class Next:
    def __init__(self, auth, account):
        self.auth, self.account = auth, uid(account)
        self.spent = False

    def _call(self, cls, path, method, *args, body=None, status=200, fresh=None):
        with SingleSend(self.auth, path, body, status, fresh) as session:
            obj = cls(api_endpoint=BASE, username=self.auth[0], password=self.auth[1],
                      login_method='basic', session=session, timeout=TIMEOUT, trust_env=False,
                      retry_attempts=1, request_log_level='')
            result = getattr(obj, method)(*args)
            need(session.used)
            return result

    def _list(self, cls, path, **filters):
        def fetch(offset):
            query = dict(limit=100, **filters, offset=offset)
            return self._call(cls, path + '?' + urlencode(query), 'list_raw', query)
        return pages(fetch, ips=cls is IP)

    def read(self):
        profile = self._call(Profile, 'profile/', 'get')
        need(profile['email'] == self.auth[0] and profile['uuid'] == self.account
             and profile['state'] == 'REGULAR' and profile['currency'] == 'EUR')
        for key in ('is_impersonate', 'is_impersonated', 'is_delegated'):
            need(key not in profile or profile[key] is False)
        for key in ('impersonator', 'acting_as', 'delegated_by'):
            need(profile.get(key) is None)
        balance = self._call(Balance, 'balance/', 'get')
        need(balance['currency'] == 'EUR')
        money(balance['balance'])
        data = self._call(VirtualRouter, 'virtual_routers/packages/', 'packages')
        packages = catalogue(data)
        routers = self._list(VirtualRouter, 'virtual_routers/')
        rows = self._list(Subscriptions, 'subscriptions/', status='all')
        subs = {number(row['id']): row for row in rows}
        need(len(subs) == len(rows))
        for row in rows:
            need(type(row['id']) is str and type(row['resource']) is str and row['resource'])
            subscription_uri(row)
        current = self._list(Subscriptions, 'subscriptions/', status='notexpired')
        expected = [row for row in rows if row['status'] != 'expired']
        def canonical(items):
            return json.dumps(sorted(items, key=lambda r: number(r['id'])), sort_keys=True)
        need(canonical(current) == canonical(expected))
        networks = {'ip': self._list(IP, 'ips/'), 'vlan': self._list(VLAN, 'vlans/')}
        return View(self.account, packages, subs, networks, routers, balance['balance'], data)

    def quote(self, body):
        expected = definition(body['resource'], instant(body['start_time']))
        need(fingerprint(body) == fingerprint(expected))
        return self._call(SubscriptionCalculator, 'subscriptioncalculator/', 'calculate_raw',
                          [body], body=body)

    def create(self, sku, permit):
        need(not self.spent)
        body, fresh = permit.consume(self.account, sku)
        self.spent = True
        return self._call(Subscriptions, 'subscriptions/', 'create_raw', [body],
                          body=body, status=201, fresh=fresh)
