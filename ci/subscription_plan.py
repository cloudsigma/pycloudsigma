"""NEXT-only policy. Proof objects are independent evidence, NOT wire schemas."""
import calendar
import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from uuid import UUID

from ci.subscription_campaign import CAMPAIGN

BASE = 'https://next.cloudsigma.com/api/2.0/'
ROUTERS = {'basic_s': 'vrouter_basic_s', 'basic_m': 'vrouter_basic_m',
           'basic_l': 'vrouter_basic_l'}
NETWORK = ('ip', 'vlan')
SKUS = (*ROUTERS.values(), *NETWORK)
MIN_COVER = timedelta(hours=2)
FRESH = timedelta(seconds=90)
PRICES, CAP = CAMPAIGN.prices, CAMPAIGN.cap


def difference(a, b):
    with localcontext() as context:
        context.prec = 40
        return money(a) - money(b)


class Hold(Exception):
    """No permission to proceed. Never print raw exceptions or provider data."""


def need(ok):
    if not ok:
        raise Hold()


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':'))
    return hashlib.sha256(data.encode()).hexdigest()


def uid(value):
    need(type(value) is str and str(UUID(value)) == value and UUID(value).int)
    return value


def number(value):
    need(type(value) in (int, str) and re.fullmatch('[1-9][0-9]{0,24}', str(value)))
    return int(value)


def money(value):
    need(type(value) is str and re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,20})?', value))
    return Decimal(value)


def instant(value):
    need(type(value) is str and re.fullmatch(
        r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)', value))
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def now():
    return datetime.now(timezone.utc)


def month_end(start):
    month = start.month % 12 + 1
    year = start.year + (month == 1)
    target = start.replace(year=year, month=month,
                           day=min(start.day, calendar.monthrange(year, month)[1]))
    noon = target.replace(hour=12, minute=0, second=0, microsecond=0)
    return noon + timedelta(days=int(noon < target))


def window(at):
    need(at.tzinfo == timezone.utc)
    start = at.replace(second=0, microsecond=0) + timedelta(minutes=5)
    need(start.date() == at.date())
    return start


def definition(sku, start):
    need(sku in SKUS and start.tzinfo == timezone.utc and not (start.second or start.microsecond))
    # Only the observed inclusive date pair is qualified. Never clamp month ends.
    need(start.date() == CAMPAIGN.day and set(PRICES) == set(SKUS))
    anniversary = start.replace(year=start.year + int(start.month == 12),
                                month=start.month % 12 + 1, hour=0, minute=0)
    end = anniversary - timedelta(microseconds=1)
    need(end.date() == CAMPAIGN.last)
    return dict(resource=sku, amount=1, auto_renew=False,
                start_time=start.isoformat().replace('+00:00', 'Z'),
                end_time=end.isoformat().replace('+00:00', 'Z'))


def validate_line(row, sku, ceiling, request, *, simulated=False, receipt=False):
    start, end = (instant(request[k]) for k in ('start_time', 'end_time'))
    need(fingerprint(request) == fingerprint(definition(sku, start)))
    need(row['resource'] == sku and type(row['amount']) is int and row['amount'] == 1)
    allowed = ('inactive',) if simulated else ('active',)
    if receipt and not simulated:
        allowed = ('active', 'inactive', 'scheduled')
    need(row['status'] in allowed)
    need(row['period'] == str(end - start) and row['auto_renew'] is False)
    need(row['free_tier'] is False and row['canceled_at'] is None and row['descendants'] == [])
    need(row['mp_contract'] is None and row.get('currency', 'EUR') == 'EUR')
    need(row['reason'] == '' and row['was_billed'] is True)
    fields = {'amount', 'auto_renew', 'free_tier', 'was_billed', 'descendants', 'discounts',
              'discount_amount', 'discount_percent', 'end_time', 'period', 'price', 'reason',
              'resource', 'start_time', 'status', 'mp_contract', 'canceled_at', 'currency'}
    if simulated:
        need(row['discounts'] == {} and money(row['discount_amount']) == 0
             and money(row['discount_percent']) == 0)
    else:
        fields.update({'id', 'uuid', 'resource_uri', 'remaining', 'subscribed_object'})
        need(row.get('discounts') in (None, {}))
        for key in ('discount_amount', 'discount_percent'):
            need(row.get(key) is None or money(row[key]) == 0)
    need(set(row) <= fields)
    for key in ('start_time', 'end_time'):
        # Unzoned wire echoes are compared as strings, never interpreted in host time.
        need(row[key] == request[key][:-1] or (not simulated and row[key] == request[key]))
    need(money(row['price']) <= money(ceiling))
    return end


def singleton(data, sku, ceiling, request, *, simulated=False, receipt=False):
    need(set(data) in ({'objects', 'price'}, {'objects', 'price', 'currency'}))
    need(data.get('currency', 'EUR') == 'EUR' and type(data['objects']) is list)
    row, = data['objects']
    need(money(data['price']) == money(row['price']) == PRICES[sku])
    validate_line(row, sku, ceiling, request, simulated=simulated, receipt=receipt)
    return row


@dataclass(frozen=True)
class Slot:
    """Provider-reviewed join to the sole package slot or sole isolated allocation."""
    account: str
    subscription: int
    amount: int
    used: int
    free: int
    exclusive: bool
    target: str | None = None  # verified public IPv4 or VLAN, not a router

    bundled: bool = False

    def usable(self, view, row):
        sku = row['resource']
        if not (self.exclusive is True and self.account == view.account
                and number(self.subscription) == number(row['id'])
                and all(type(n) is int and n >= 0 for n in (self.amount, self.used, self.free))
                and self.amount == row['amount'] == self.used + self.free and self.free):
            return False
        if sku in NETWORK:
            if self.amount != 1 or len(view.network[sku]) != 1 or self.target is None:
                return False
            allocation, = view.network[sku]
            if not (self.target == row['subscribed_object'] == allocation['uuid']
                    and allocation.get('owner', {}).get('uuid') == view.account
                    and allocation.get('grantees') == []
                    and allocation.get('is_bundled') is self.bundled
                    and type(self.bundled) is bool
                    and number(allocation['subscription']['id']) == self.subscription):
                return False
            if sku == 'ip':
                address = ipaddress.IPv4Address(self.target)
                return (address.is_global and not address.is_multicast and not address.is_reserved
                        and allocation.get('server', False) is None)
            return uid(self.target) == self.target and allocation.get('servers') == []
        links = view.packages[sku]['subscriptions']
        if self.target is not None or row['subscribed_object'] is not None or len(links) != 1:
            return False
        link, = links
        quantities = ('amount', 'used_quantity', 'available_quantity')
        return (set(link) == {'id', *quantities} and number(link['id']) == self.subscription
                and all(type(link[key]) is int for key in quantities)
                and tuple(link[key] for key in quantities) == (self.amount, self.used, self.free))


@dataclass
class Evidence:
    # No stock, benefits or occupancy proof is inferred from a calculator.
    sale: frozenset = frozenset()
    slots: dict = field(default_factory=dict)
    includes: dict = field(default_factory=dict)
    # Individual resource identifiers, not prefixes or guessed aliases.
    # A bandwidth/traffic plan is not a router grant. Never ignore residual
    # allocations, descendants, or unreviewed SKUs in the full inventory.
    unrelated: frozenset = frozenset((
        'cpu', 'mem', 'dssd', 'hdd', 'tx', 'intel_cpu', 'intel_mem',
        'obj_nvme', 'obj_traffic', 'bandwidth_50',
    ))


@dataclass
class View:
    account: str
    packages: dict
    subscriptions: dict  # ID -> row, all statuses
    network: dict
    routers: list
    balance: str
    catalogue: dict

    def digest(self):
        return fingerprint(vars(self))


def catalogue(data):
    need(set(data) == {'packages', 'schema_version', 'selection', 'legacy_create_fallback',
                       'quantity_is_snapshot', 'wan_aliases_enabled'})
    need(data['legacy_create_fallback'] is False and data['quantity_is_snapshot'] is True)
    need(type(data['schema_version']) is int and type(data['selection']) is str
         and type(data['wan_aliases_enabled']) is bool and type(data['packages']) is list)
    result = {}
    for row in data['packages']:
        sku = row['resource']
        need(row['type'] == row['name'] and ROUTERS.get(row['type']) == sku and sku in ROUTERS.values())
        need(sku not in result and type(row['purchase_allowed']) is bool
             and type(row['subscriptions']) is list)
        need(set(row) <= {'label', 'name', 'type', 'resource', 'purchase_allowed', 'subscriptions',
                          'bandwidth', 'control_policy', 'features', 'limits', 'resource_profile'})
        result[sku] = row
    need(result.keys() == set(ROUTERS.values()))  # new/retired tier requires review
    return result


def bound_time(row, key, requests):
    request = requests.get(number(row['id']))
    if request is not None:
        need(row[key] in (request[key], request[key][:-1]))
        return instant(request[key])
    return instant(row[key])


def classify(view, proof, at, requests=None):
    requests = requests or {}
    groups = {sku: [] for sku in SKUS}
    for row in view.subscriptions.values():
        sku = row['resource']
        if sku not in groups:
            need(sku in proof.unrelated and row['subscribed_object'] is None
                 and row['descendants'] == [] and row['status'] == 'active')
            continue
        groups[sku].append(row)
    result = {}
    for sku, rows in groups.items():
        package = view.packages.get(sku)
        result[sku] = 'unavailable' if package and not package['purchase_allowed'] else 'hold'
        if view.routers:
            continue  # no established router occupancy/alias projection
        current = []
        for row in rows:
            if (row['status'] == 'expired'
                    and bound_time(row, 'start_time', requests) < bound_time(row, 'end_time', requests) < at
                    and row['auto_renew'] is False and row['descendants'] == []
                    and row['subscribed_object'] is None and row['canceled_at'] is None):
                continue
            current.append(row)
        if current or (package and package['subscriptions']):
            result[sku] = 'hold'
        if not current:
            links = package['subscriptions'] if package else view.network[sku]
            if not links and sku not in proof.slots and result[sku] != 'unavailable':
                result[sku] = 'missing'
        elif len(current) == 1 and sku in proof.slots:
            row, = current
            if (row['status'] == 'active' and row['canceled_at'] is None and row['descendants'] == []
                    and type(row['amount']) is int and type(row['auto_renew']) is bool
                    and bound_time(row, 'start_time', requests) <= at
                    and bound_time(row, 'end_time', requests) > at + MIN_COVER
                    and proof.slots[sku].usable(view, row)):
                result[sku] = 'reuse'
    return result


def eligible(states, sku):
    """Never purchase standalones ahead of a possible router inclusion."""
    routers = [states[key] for key in ROUTERS.values() if states[key] != 'unavailable']
    return bool(routers and states[sku] == 'missing' and
                (sku not in NETWORK or all(value == 'reuse' for value in routers)))


@dataclass(frozen=True)
class Review:
    """Independent, per-snapshot sale/stock, inclusions and isolation audit.

    Never constructed from a calculator or a successful login. No CLI override.
    isolated maps SKU to (subscription ID, UUID, allocation or None, bundled).
    """
    account: str
    snapshot: str
    stock: frozenset
    includes: dict
    isolated: dict


def project(view, review=None):
    """Candidate joins only. No independent review means no sale or reusable grant."""
    proof = Evidence()
    if review is None:
        return proof
    need(review.account == view.account and review.snapshot == view.digest() and not view.routers)
    need(type(review.stock) is frozenset and review.stock <= set(SKUS)
         and review.stock <= review.includes.keys() <= set(SKUS)
         and review.isolated.keys() <= set(SKUS))
    for key in review.includes:
        extras = review.includes[key]
        need(type(extras) is tuple and len(extras) == len(set(extras))
             and set(extras) <= set(NETWORK) and (not extras or key not in NETWORK))
        if key in review.stock and key not in NETWORK:
            need(view.packages[key]['purchase_allowed'] is True)
    proof.sale = review.stock
    proof.includes = dict(review.includes)
    for sku, (key, identifier, target, bundled) in review.isolated.items():
        row = view.subscriptions[number(key)]
        need(row['uuid'] == uid(identifier) and row['resource'] == sku and type(bundled) is bool)
        if sku in NETWORK:
            slot = Slot(view.account, number(key), 1, 0, 1, True, target, bundled)
        else:
            need(not bundled and target is None)
            link, = view.packages[sku]['subscriptions']
            slot = Slot(view.account, number(key), link['amount'], link['used_quantity'],
                        link['available_quantity'], True)
        need(slot.usable(view, row))
        proof.slots[sku] = slot
    return proof
