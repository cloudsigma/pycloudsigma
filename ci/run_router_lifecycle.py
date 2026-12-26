"""Prepaid NEXT router protocol simulation. No live adapter or authorization input."""
import json
import logging
import os
from pathlib import Path
import sys


def main(args):
    if args or not sys.flags.isolated or not sys.flags.dont_write_bytecode or sys.flags.optimize:
        print('HOLD: offline simulation only. No live router adapter.')
        return 1
    os.environ['CLOUDSIGMA_CONFIG'] = os.devnull
    logging.disable(logging.CRITICAL)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run_extended as checks  # installs and tests the socket denial before SDK import
    from importlib.metadata import distribution
    import unittest
    import cloudsigma
    sdk = Path(cloudsigma.__file__).resolve()
    if 'site-packages' not in sdk.parts or sdk != distribution('cloudsigma').locate_file(
            'cloudsigma/__init__.py').resolve():
        return 1
    sys.path.insert(0, str(checks.ROOT))
    roster = (checks.ROOT / 'ci/router-lifecycle-tests.txt').read_text().splitlines()
    expected = set(roster)
    checks.check_ids('roster', roster, expected)
    loader = unittest.TestLoader()
    suite = loader.discover(str(checks.ROOT / 'tests_extended'), 'router_lifecycle_cases.py')
    if not expected or loader.errors:
        print('HOLD: check the entitlement integration and roster in docs/router-lifecycle-qa.md.')
        return 1
    checks.check_ids('discovery', checks.test_ids(suite), expected)
    result = unittest.TextTestRunner(verbosity=2, resultclass=checks.Result).run(suite)
    checks.check_ids('successes', result.passed, expected)
    return int(not result.wasSuccessful() or result.testsRun != len(expected))


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (Exception, KeyboardInterrupt):
        print('HOLD: simulation incomplete. See docs/router-lifecycle-qa.md.')
        sys.exit(1)


from dataclasses import asdict, dataclass, replace  # noqa: E402
from ipaddress import IPv4Address, IPv4Network  # noqa: E402
from time import monotonic  # noqa: E402

import requests  # noqa: E402
import cloudsigma.errors  # noqa: E402
from cloudsigma.resource import Profile  # noqa: E402
from cloudsigma.virtual_router import VirtualRouter  # noqa: E402

from ci.run_next_extended import absence_error, decode, singleton  # noqa: E402
from ci.subscription_once import locked, proof_data, record  # noqa: E402
from ci.subscription_plan import (BASE, NETWORK, ROUTERS, Hold, Slot, View, Evidence, catalogue, classify,  # noqa: E402
                                  fingerprint, need, number, uid)

ROOT = BASE + 'virtual_routers/'
SCOPE = 'prepaid:one-logical:auto-start:contained-wan:stop:delete:no-traffic:no-ha'


@dataclass(frozen=True)
class SimulationSlot(Slot):
    """Offline fixture projection; never a provider wire-policy substitute."""
    def usable(self, view, row):
        if not (self.exclusive is True and self.account == view.account
                and number(self.subscription) == number(row['id'])
                and all(type(n) is int and n >= 0 for n in
                        (self.amount, self.used, self.free))
                and self.amount == row['amount'] == self.used + self.free and self.free):
            return False
        sku = row['resource']
        if sku in NETWORK:
            links = view.network[sku]
            return (self.amount == 1 and len(links) == 1
                    and set(links[0]) == {'uuid'} and self.target is not None
                    and self.target == row['subscribed_object'] == links[0]['uuid'])
        package = view.packages[sku]
        return (self.target is row['subscribed_object'] is None
                and len(package['subscriptions']) == 1
                and package['subscriptions'] == [{'normalized': True}])


@dataclass(frozen=True)
class Grant:
    account: str
    kind: str
    slot: int
    address: str
    vlan: str
    nonce: str
    origin: str
    scope: str
    extra_eur: str
    baseline: str
    isolation: str
    issued: int
    expires: int


def definition(g):
    # Only TEST-NET-1, never a routable address. Not a deployable example.
    need(type(g.address) is str and IPv4Address(g.address) in IPv4Network('192.0.2.0/24'))
    lan = dict(name='LAN 1', order=1, vlan=uid(g.vlan), ipv4_enabled=True,
               ipv6_enabled=False, ipv4_ipv6_enabled=False, ipv6_exposed=False,
               ip_address='192.168.10.1/24', ip_address_v6='', default_gateway='',
               router_advertiser=False, dhcp=False, dhcp_ip_range={'from': '', 'to': ''},
               ip_aliases=[])
    ip = dict(dhcp_client=True, vlan='', upstream_lines='', ip_address='', ip_address_v6='',
              default_gateway='', ipv6_automatic=False, router_ipv6_default_gateway='')
    upstream = dict(wan_type='internet', internet_protocol='ipv4', ip_config=ip,
                    ipv4_address=[dict(ip=g.address, order=1)], ipv6_address='',
                    wan_ip_aliases=[], vpn=dict(active=False))
    nat = dict(active=False, port_forwarding=[], address_forwarding_active=False, address_forwarding=[])
    config = dict(name='qa-' + uid(g.nonce), lan_interface=[lan], upstream=upstream,
                  firewall=dict(active=False, policies=[]), routes=[], openvpn_users=[],
                  vpn=dict(active=False, tunnels=[]), nat=nat)
    return dict(type=g.kind, subscription_id=g.slot, configuration=config)


@dataclass
class Snapshot:
    """Normalized, independent fixture evidence, not a provider wire schema."""
    view: View
    proof: Evidence
    isolation: str  # independent attestation for the reserved pair and HA exclusion
    attachments: tuple  # exact router references on WAN and VLAN, no other use

    def digest(self):
        return fingerprint([self.view.digest(), proof_data(self.proof), self.isolation, self.attachments])

    def check(self, g, at, router=None):
        view, proof = self.view, self.proof
        sku = ROUTERS[g.kind]
        need(uid(view.account) == uid(g.account) and uid(self.isolation) == g.isolation)
        need(g.origin == BASE and g.scope == SCOPE and g.extra_eur == '0')
        need(type(g.slot) is int and g.slot == number(g.slot))
        need(self.attachments == (router, router) and view.routers == ([router] if router else []))
        need(fingerprint(catalogue(view.catalogue)) == fingerprint(view.packages)
             and view.packages[sku]['purchase_allowed'] is True)
        slots = dict(proof.slots)
        slot = slots[sku]
        need(type(slot.amount) is int and slot.amount == 1 and slot.subscription == g.slot and slots['ip'].target == g.address
             and slots['vlan'].target == g.vlan)
        # Reverse ONLY the expected one-slot delta, then match the entire approved snapshot.
        need(type(slot.free) is int and type(slot.used) is int and slot.used == int(bool(router)))
        slots[sku] = replace(slot, used=0, free=slot.free + slot.used)
        clean = replace(self, view=replace(view, routers=[]), proof=replace(proof, slots=slots),
                        attachments=(None, None))
        need(clean.digest() == g.baseline)
        projected = {key: SimulationSlot(**asdict(value))
                     for key, value in clean.proof.slots.items()}
        proof = replace(clean.proof, slots=projected)
        states = classify(clean.view, proof, at)
        for key in (sku, 'ip', 'vlan'):
            sub = slots[key].subscription
            row = view.subscriptions[sub]
            need(states[key] == 'reuse' and row['resource'] == key and number(row['id']) == sub
                 and row['auto_renew'] is False and type(sub) is int)


class Simulation(requests.Session):
    """Terminate prepared SDK calls in memory. Never call a Requests adapter."""
    def __init__(self, model, grant):
        super().__init__()
        self.adapters.clear()
        self.model, self.g = model, grant
        self.router = self.expected = None
        self.calls, self.start = 0, monotonic()
        self.consumed = set()
        self.armed = None
        options = dict(api_endpoint=BASE, username='simulation', password='simulation',
                       session=self, login_method='basic', request_log_level='',
                       retry_attempts=1, trust_env=False, timeout=(4, 10))
        self.sdk, self.profile = VirtualRouter(**options), Profile(**options)

    def budget(self):
        g = self.g
        now = self.model.now()
        need(type(g.issued) is type(g.expires) is int and 0 < g.expires - g.issued <= 300)
        need(g.issued <= now.timestamp() < g.expires and monotonic() - self.start < 120)
        need(self.calls < 72)
        return now

    def send(self, request, **options):
        method, url, body = self.expected
        self.expected = None
        need(not self.trust_env and options['allow_redirects'] is False and options['verify'] is True
             and options['timeout'] == (4, 10) and not options.get('proxies') and not options.get('cert'))
        need(request.method == method and request.url == url and 'Cookie' not in request.headers
             and 'Host' not in request.headers and request.headers['Authorization'].startswith('Basic '))
        need(request.body == (None if body is None else json.dumps(body)))
        self.budget()
        self.calls += 1
        status, data = self.model.reply(method, url, body)
        response = requests.Response()
        response.status_code = status
        response._content = b'' if data is None else json.dumps(data, allow_nan=False).encode()
        need(len(response.content) <= 512 * 1024)
        return response

    def call(self, action, *args):
        key = self.router
        path = ROOT + uid(key) + '/' if key else None
        if action in ('create_definition', 'stop', 'delete'):
            need(action == self.armed and action not in self.consumed)
            self.armed = None
            self.consumed.add(action)  # even a lost response spends this write
        if action == 'profile':
            self.expected = ('GET', BASE + 'profile/', None)
            profile = self.profile.get()
            need(self.expected is None and self.profile.c.resp.status_code == 200)
            need(decode(self.profile.c.resp.content) == profile)
            return profile
        if action == 'create_definition':
            need(not key and args == (definition(self.g),))
            self.expected = ('POST', ROOT, definition(self.g))
        elif action == 'list_raw':
            self.expected = ('GET', ROOT + '?limit=2&offset=0', None)
        elif action == 'packages':
            self.expected = ('GET', ROOT + 'packages/', None)
        else:
            need(path and args == (key,))
            if action == 'stop':
                self.expected = ('POST', path + 'action/?do=stop', {})
            elif action == 'delete':
                self.expected = ('DELETE', path, None)
            else:
                suffix = {'get': '', 'resource_profile': 'resource-profile/',
                          'service_capabilities': 'service-capabilities/', 'ha_status': 'ha/'}[action]
                self.expected = ('GET', path + suffix, None)
        result = getattr(self.sdk, action)(*args)
        response = self.sdk.c.resp
        need(self.expected is None)
        if action in ('stop', 'delete'):
            need(response.status_code in ((202,) if action == 'stop' else (202, 204))
                 and response.content == b'' and result is None)
        else:
            raw = decode(response.content)
            if action == 'create_definition':
                need(response.status_code == 201 and set(raw) == {'objects'} and singleton(raw) == result)
            else:
                need(response.status_code == 200 and raw == result)
        return result

    def custody(self):
        need(self.call('profile') == dict(uuid=self.g.account, state='REGULAR', currency='EUR'))
        snapshot = self.model.snapshot()
        need(fingerprint(self.call('packages')) == fingerprint(snapshot.view.catalogue))
        rows = [{'uuid': self.router}] if self.router else []
        listing = self.call('list_raw', {'limit': 2, 'offset': 0})
        need(fingerprint(listing) == fingerprint(dict(objects=rows, meta=dict(
            limit=2, offset=0, total_count=len(rows)))))
        snapshot.check(self.g, self.budget(), self.router)
        if not self.router:
            return None
        row = singleton(self.call('get', self.router))
        expected = dict(definition(self.g), uuid=self.router, owner={'uuid': self.g.account})
        need(fingerprint({k: row[k] for k in expected}) == fingerprint(expected))
        need(fingerprint(self.call('ha_status', self.router)) == fingerprint({'enabled': False}))
        return row

    def stable(self, *, after_stop=False):
        # Bounded synthetic ticks, not real polling intervals. No implicit start.
        for _ in range(4):
            row = self.custody()
            state = row['state']
            need(state in ('starting', 'started', 'stopping', 'stopped'))
            if row['status'] != state or row['jobs'] != []:
                continue
            if after_stop:
                if state == 'stopped':
                    return row
            elif state == 'started' and row['config_status'] != 'apply_pending':
                return row
        # Known idle target, but startup or sync could not be credited. Recheck for cleanup.
        need(not after_stop and state == row['status'] and state in ('started', 'stopped')
             and row['jobs'] == [])
        return row

    def absent(self):
        for _ in range(4):
            try:
                self.call('get', self.router)
            except cloudsigma.errors.ClientError as exc:
                need(exc.status_code == self.sdk.c.resp.status_code == 404)
                first = decode(self.sdk.c.resp.content)
                absence_error(first)
                self.budget()
                self.calls += 1
                status, second = self.model.direct(ROOT + self.router + '/')
                need(status == 404 and first == second)
                absence_error(second)
                self.router = None
                self.custody()
                return
        raise Hold()

    def run(self, fd, seen):
        g = self.g
        self.custody()
        need(self.model.authorize(fingerprint(asdict(g))) is True)
        self.custody()
        at = self.budget().timestamp()
        need(at - g.issued <= 90 and g.expires - at >= 120)
        record(fd, g.kind + '.intent', asdict(g))
        self.armed = 'create_definition'
        created = self.call('create_definition', definition(g))
        self.router = uid(created['uuid'])
        need(set(created) == {'uuid'} and self.router not in (g.account, g.vlan, g.nonce))
        need(self.router not in seen)
        seen.add(self.router)
        receipt = dict(intent=fingerprint(asdict(g)), router=self.router)
        record(fd, g.kind + '.accepted', receipt)
        row = self.stable()
        desired, applied = row['desired_configuration_version'], row['applied_configuration_version']
        synced = (type(desired) is type(applied) is int and desired == applied >= 1
                  and row['registration_status'] == 'registered' and row['config_status'] == 'in_sync'
                  and row['config_error'] is None and row['config_error_code'] is None)
        passed = False
        if row['state'] == 'started':
            profile = self.call('resource_profile', self.router)
            try:
                caps = self.call('service_capabilities', self.router)
            except cloudsigma.errors.ServerError as exc:
                # A qualified pending response is not evidence of entitlement loss.
                need(exc.status_code == 503 and decode(self.sdk.c.resp.content) == {
                    'code': 'SERVICE_CAPABILITIES_UNAVAILABLE', 'unavailable_reason': 'apply_pending'})
            else:
                passed = synced and fingerprint([profile, caps]) == self.model.expected_features(g.kind)
            need(fingerprint(self.custody()) == fingerprint(row))
            record(fd, g.kind + '.stop', receipt)
            self.armed = 'stop'
            self.call('stop', self.router)
            self.stable(after_stop=True)
        stopped = self.custody()
        need(stopped['state'] == stopped['status'] == 'stopped' and stopped['jobs'] == [])
        record(fd, g.kind + '.delete', receipt)
        self.armed = 'delete'
        self.call('delete', self.router)
        self.absent()
        record(fd, g.kind + '.released', dict(receipt, passed=passed))
        need(passed)


def exercise(model, grants, directory):
    """One locked batch, no resume, no second fixture after any uncertainty."""
    with locked(directory) as fd:
        need(not os.listdir(fd) and 0 < len(grants) <= len(ROUTERS))
        need(all(g.account == grants[0].account and g.kind in ROUTERS for g in grants))
        need(len({g.nonce for g in grants}) == len({g.kind for g in grants}) == len(grants))
        seen = set()
        for g in grants:
            with Simulation(model, g) as simulation:
                simulation.run(fd, seen)
