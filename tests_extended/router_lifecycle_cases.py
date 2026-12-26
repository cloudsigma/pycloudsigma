"""Closed, synthetic model. No provider wire format or authority is inferred."""
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

from ci import run_router_lifecycle as life
from ci.run_next_extended import Stop
from ci.subscription_once import locked
from ci.subscription_plan import BASE, ROUTERS, SKUS, Evidence, Hold, Slot, View, fingerprint


def ident(n):
    return str(UUID(int=n))


class Model:
    def __init__(self):
        self.at = datetime(2026, 12, 25, tzinfo=timezone.utc)
        self.key = self.kind = self.body = self.state = None
        self.writes, self.reads = [], []
        self.directory = None
        self.snapshot_number = 0
        self.project = lambda view: None
        self.alter = lambda path, status, body: (status, body)
        self.authorizations = set()
        self.account = ident(100)
        self.packages = {sku: dict(name=k, type=k, resource=sku, purchase_allowed=True,
                                   subscriptions=[{'normalized': True}]) for k, sku in ROUTERS.items()}
        catalogue = dict(packages=list(self.packages.values()), schema_version=1, selection='fixture',
                         legacy_create_fallback=False, quantity_is_snapshot=True, wan_aliases_enabled=False)
        subscriptions, slots, network = {}, {}, {}
        for i, sku in enumerate(SKUS, 1):
            target = {'ip': '192.0.2.9', 'vlan': ident(101)}.get(sku)
            if target:
                network[sku] = [{'uuid': target}]
            subscriptions[i] = dict(resource=sku, id=str(i), uuid=ident(i), amount=1, status='active',
                                    auto_renew=False, start_time=self.at.isoformat(), canceled_at=None,
                                    end_time=(self.at + timedelta(days=3)).isoformat(),
                                    descendants=[], subscribed_object=target)
            slots[sku] = Slot(self.account, i, 1, 0, 1, True, target)
        view = View(self.account, self.packages, subscriptions, network, [], '0', catalogue)
        self.base = life.Snapshot(view, Evidence(slots=slots), ident(102), (None, None))
        epoch = int(self.at.timestamp())
        self.grants = [life.Grant(self.account, kind, slots[sku].subscription, slots['ip'].target,
                                  slots['vlan'].target, ident(200 + i), BASE, life.SCOPE, '0',
                                  self.base.digest(), self.base.isolation, epoch, epoch + 240)
                       for i, (kind, sku) in enumerate(ROUTERS.items())]
        self.authorizations.update(fingerprint(asdict(g)) for g in self.grants)

    def now(self):
        return self.at

    def authorize(self, digest):
        if digest not in self.authorizations:
            return False
        self.authorizations.remove(digest)
        return True

    def snapshot(self):
        self.snapshot_number += 1
        snap = deepcopy(self.base)
        if self.key:
            snap.view.routers = [self.key]
            snap.attachments = (self.key, self.key)
            slots = snap.proof.slots
            sku = ROUTERS[self.kind]
            slots[sku] = replace(slots[sku], used=1, free=0)
        self.project(snap)
        return snap

    def reply(self, method, url, body):
        if method == 'GET' and url == BASE + 'profile/':
            return self.alter('profile/', 200, dict(uuid=self.account, state='REGULAR', currency='EUR'))
        path = url.removeprefix(life.ROOT)
        if method == 'GET':
            self.reads.append(path)
            status, value = self.read(path)
        else:
            if path == '' and method == 'POST' and not self.key:
                self.kind, self.body = body['type'], deepcopy(body)
                self.key, self.state = ident(300 + len(self.writes)), 'started'
                action, status, value = 'intent', 201, {'objects': [{'uuid': self.key}]}
            elif method == 'POST' and path == self.key + '/action/?do=stop' and body == {}:
                self.state = 'stopped'
                action, status, value = 'stop', 202, None
            elif method == 'DELETE' and self.state == 'stopped' and path == self.key + '/':
                self.deleted, self.key = self.key, None
                action, status, value = 'delete', 204, None
            else:
                raise AssertionError('unexpected write')
            marker = self.directory / (self.kind + '.' + action)
            if marker.stat().st_mode & 0o777 != 0o600 or not json.loads(marker.read_text()):
                raise AssertionError('missing private intent')
            self.writes.append((self.kind, action))
        return self.alter(path, status, deepcopy(value))

    def expected_features(self, kind):
        return fingerprint([{'type': kind}, {'fixture': kind}])

    def read(self, path):
        if path == '?limit=2&offset=0':
            rows = [{'uuid': self.key}] if self.key else []
            return 200, dict(objects=rows, meta=dict(limit=2, offset=0, total_count=len(rows)))
        if path == 'packages/':
            return 200, self.base.view.catalogue
        if not self.key and path == self.deleted + '/':
            return 404, {'error_type': 'notexist'}
        suffix = path.removeprefix(self.key + '/')
        if suffix:
            return 200, {'resource-profile/': {'type': self.kind}, 'ha/': {'enabled': False},
                         'service-capabilities/': {'fixture': self.kind}}[suffix]
        return 200, dict(self.body, uuid=self.key, owner={'uuid': self.account}, state=self.state,
                         status=self.state, registration_status='registered', config_status='in_sync',
                         config_error=None, config_error_code=None, jobs=[], desired_configuration_version=1,
                         applied_configuration_version=1)

    def direct(self, url):
        if url != life.ROOT + self.deleted + '/' or self.key:
            raise AssertionError('wrong direct target')
        self.reads.append('independent')
        return 404, {'error_type': 'notexist'}


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Model()
        self.root = self.p.directory = Path(tmp.name).resolve()
        self.grants = self.p.grants
        self.first = self.grants[0]

    def exercise(self):
        life.exercise(self.p, self.grants, self.root)

    def block(self, count=0):
        with self.assertRaises((Hold, Stop, TimeoutError)):
            self.exercise()
        self.assertEqual(len(self.p.writes), count)
        if count:
            self.assertEqual({kind for kind, _ in self.p.writes}, {self.first.kind})
            with self.assertRaises(Hold):
                life.exercise(self.p, self.grants[1:], self.root)
            self.assertEqual(len(self.p.writes), count)

    def test_three_serial_complete_only_after_release(self):
        self.exercise()
        self.assertEqual(self.p.writes, [(k, op) for k in ROUTERS for op in ('intent', 'stop', 'delete')])
        for suffix in ('resource-profile/', 'service-capabilities/', 'independent'):
            self.assertEqual(sum(p.endswith(suffix) for p in self.p.reads), 3)
        self.assertTrue(all((self.root / (k + '.released')).exists() for k in ROUTERS))
        with self.assertRaises(Hold):
            self.exercise()
        self.assertEqual(len(self.p.writes), 9)

    def test_one_slot_independent_of_other_unreserved_types(self):
        self.grants = self.grants[1:2]
        self.exercise()
        self.assertEqual(len(self.p.writes), 3)
        self.assertEqual(self.p.writes[0][0], self.grants[0].kind)

    def test_closed_definition(self):
        body = life.definition(self.first)
        self.assertEqual(set(body), {'type', 'configuration', 'subscription_id'})
        cfg = body['configuration']
        self.assertEqual(cfg['upstream']['ipv4_address'], [{'ip': self.first.address, 'order': 1}])
        lan, = cfg['lan_interface']
        self.assertEqual(lan['vlan'], self.first.vlan)
        self.assertFalse(lan['dhcp'] or cfg['nat']['active'] or cfg['vpn']['active'])
        self.assertEqual(lan['dhcp_ip_range'], {'from': '', 'to': ''})
        self.assertNotIn('services', cfg)
        self.assertNotIn('uuid', json.dumps(body))
        with self.assertRaises(Hold):
            life.definition(replace(self.first, address='127.0.0.1'))

    def test_wrong_scope_or_identity_even_if_authorized(self):
        for field, value in [('account', ident(31)), ('origin', 'https://invalid/'), ('slot', True),
                             ('slot', 2), ('address', '192.0.2.10'), ('vlan', ident(20)),
                             ('extra_eur', '1'), ('scope', 'prepaid'), ('isolation', ident(77))]:
            with self.subTest(field=field):
                self.grants[0] = replace(self.first, **{field: value})
                self.p.authorizations.add(fingerprint(asdict(self.grants[0])))
                self.block()

    def test_catalogue_not_authority(self):
        self.p.authorizations.clear()
        self.block()

    def test_expired_before_first_send(self):
        self.p.at += timedelta(minutes=5)
        self.block()

    def test_duplicate_grant(self):
        self.grants.append(self.first)
        self.block()

    def test_private_lock_contention(self):
        with locked(self.root), self.assertRaises(BlockingIOError):
            self.exercise()
        self.assertFalse(self.p.writes)

    def test_incomplete_prior_attempt(self):
        (self.root / 'prior.intent').touch(mode=0o600)
        self.block()

    def test_busy_slot_even_if_snapshot_pinned(self):
        slots = self.p.base.proof.slots
        slots[SKUS[0]] = replace(slots[SKUS[0]], used=1, free=0)
        self.grants[0] = replace(self.first, baseline=self.p.base.digest())
        self.p.authorizations.add(fingerprint(asdict(self.grants[0])))
        self.block()

    def test_changed_attachment_immediately_before_create(self):
        def drift(snap):
            if self.p.snapshot_number == 2:
                snap.attachments = (ident(99), None)
        self.p.project = drift
        self.block()

    def test_multiple_create_results(self):
        def alter(path, status, data):
            if status == 201:
                data['objects'] *= 2
            return status, data
        self.p.alter = alter
        self.block(1)

    def lost(self, target, count):
        def alter(path, status, data):
            if status == target:
                raise TimeoutError()
            return status, data
        self.p.alter = alter
        self.block(count)

    def test_lost_create_response(self):
        self.lost(201, 1)

    def test_lost_stop_response(self):
        self.lost(202, 2)

    def test_lost_delete_response(self):
        self.lost(204, 3)

    def test_drift_before_stop(self):
        def alter(path, status, data):
            if self.p.snapshot_number == 4 and path == self.p.key + '/':
                data['owner']['uuid'] = ident(98)
            return status, data
        self.p.alter = alter
        self.block(1)

    def test_binding_drift_before_delete(self):
        def alter(path, status, data):
            if self.p.snapshot_number == 6 and path == self.p.key + '/':
                data['subscription_id'] = 2
            return status, data
        self.p.alter = alter
        self.block(2)

    def test_ha_cannot_be_assumed(self):
        def alter(path, status, data):
            if path.endswith('/ha/'):
                data['enabled'] = True
            return status, data
        self.p.alter = alter
        self.block(1)

    def test_pending_stop_never_deleted(self):
        def alter(path, status, data):
            if status == 200 and data.get('state') == 'stopped':
                data.update(state='stopping', status='stopping')
            return status, data
        self.p.alter = alter
        self.block(2)
        self.assertLess(len(self.p.reads), 48)

    def test_failed_sync_cleaned_but_not_credited(self):
        def alter(path, status, data):
            if status == 200 and data.get('state') == 'started':
                data['desired_configuration_version'] = True
            return status, data
        self.p.alter = alter
        self.block(3)
        self.assertIs(json.loads((self.root / (self.first.kind + '.released')).read_text())['passed'], False)

    def test_ambiguous_404(self):
        self.p.alter = lambda path, s, data: (s, {'error': 'denied'} if s == 404 else data)
        self.block(3)

    def test_unpaired_404(self):
        self.p.direct = lambda url: (403, {'error_type': 'notexist'})
        self.block(3)

    def test_lingering_attachment(self):
        def drift(snap):
            if hasattr(self.p, 'deleted'):
                snap.attachments = (None, self.p.deleted)
        self.p.project = drift
        self.block(3)

    def test_slot_not_recovered(self):
        def drift(snap):
            if hasattr(self.p, 'deleted'):
                slots = snap.proof.slots
                slots[SKUS[0]] = replace(slots[SKUS[0]], free=0, used=1)
        self.p.project = drift
        self.block(3)

    def test_list_not_recovered(self):
        def alter(path, status, data):
            if path.startswith('?') and hasattr(self.p, 'deleted'):
                data['meta']['total_count'] = 1
            return status, data
        self.p.alter = alter
        self.block(3)

    def test_no_autostart_cleanup_without_start_or_stop(self):
        def alter(path, status, data):
            if status == 201:
                self.p.state = 'stopped'
            return status, data
        self.p.alter = alter
        self.block(2)
        self.assertEqual([op for _, op in self.p.writes], ['intent', 'delete'])

    def test_async_read_convergence_and_accepted_delete(self):
        def alter(path, status, data):
            if status == 200 and data.get('state') == 'started' and self.p.snapshot_number == 3:
                data['config_status'] = 'apply_pending'
            if status == 200 and data.get('state') == 'stopped' and self.p.snapshot_number == 6:
                data.update(state='stopping', status='stopping')
            return (202 if status == 204 else status), data
        self.p.alter = alter
        self.grants = self.grants[:1]
        self.exercise()
        self.assertEqual(self.p.snapshot_number, 9)

    def test_mismatched_capabilities_cleaned_not_credited(self):
        def alter(path, status, data):
            if path.endswith('/service-capabilities/'):
                data['fixture'] = 'different'
            return status, data
        self.p.alter = alter
        self.block(3)

    def test_owner_disagrees_with_network_reservation(self):
        slots = self.p.base.proof.slots
        slots['ip'] = replace(slots['ip'], account=ident(55))
        self.grants[0] = replace(self.first, baseline=self.p.base.digest())
        self.p.authorizations.add(fingerprint(asdict(self.grants[0])))
        self.block()

    def test_wrong_create_status(self):
        self.p.alter = lambda path, s, data: (200 if s == 201 else s, data)
        self.block(1)

    def test_manual_live_path_is_not_implemented(self):
        with patch('builtins.print'):
            self.assertEqual(life.main(['live']), 1)
        with life.Simulation(self.p, self.first) as sim:
            self.assertFalse(sim.adapters)
            with self.assertRaises(Hold):
                sim.call('start', ident(99))
        self.assertFalse(self.p.writes)

    def test_fresh_profile_mismatch_blocks_delete(self):
        def change(path, status, data):
            if path == 'profile/' and self.p.snapshot_number == 5:
                data['uuid'] = ident(88)
            return status, data
        self.p.alter = change
        self.block(2)

    def test_no_cleanup_reserve(self):
        self.grants[0] = replace(self.first, expires=self.first.issued + 60)
        self.p.authorizations.add(fingerprint(asdict(self.grants[0])))
        self.block()

    def test_pending_jobs_prohibit_stop(self):
        def change(path, status, data):
            if status == 200 and 'jobs' in data:
                data['jobs'] = [{'status': 'pending'}]
            return status, data
        self.p.alter = change
        self.block(1)

    def test_no_write_replay_in_session(self):
        def change(path, status, data):
            if status == 201:
                raise TimeoutError()
            return status, data
        self.p.alter = change
        with locked(self.root) as fd, life.Simulation(self.p, self.first) as sim:
            with self.assertRaises(TimeoutError):
                sim.run(fd, set())
            with self.assertRaises(Hold):
                sim.call('create_definition', life.definition(self.first))
        self.assertEqual(len(self.p.writes), 1)

    def test_direct_unarmed_writes_rejected(self):
        with life.Simulation(self.p, self.first) as sim:
            with self.assertRaises(Hold):
                sim.call('create_definition', life.definition(self.first))
            sim.router = ident(80)
            for action in ('delete', 'stop'):
                with self.assertRaises(Hold):
                    sim.call(action, sim.router)
        self.assertFalse(self.p.writes)

    def test_pending_capabilities_no_rebind_or_credit(self):
        def change(path, status, data):
            if path.endswith('service-capabilities/'):
                return 503, {'code': 'SERVICE_CAPABILITIES_UNAVAILABLE', 'unavailable_reason': 'apply_pending'}
            return status, data
        self.p.alter = change
        self.block(3)


class RouterObservation(unittest.TestCase):
    def fixture(self):
        return dict(type="basic", package="basic_s", subscription_id=17,
                    state="started", status="running", registration_status="registered",
                    config_status="in_sync", config_error_code=None, config_error=None,
                    jobs=[], desired_configuration_version=2,
                    applied_configuration_version=2)

    def test_create_package_and_positive_integer_slot(self):
        from ci.router_observation import valid_create_request
        for package in ("basic_s", "basic_m", "basic_l"):
            self.assertTrue(valid_create_request(package, {"type": package, "subscription_id": 17}))
        for body in ({"type": "basic", "subscription_id": 17},
                     {"type": "basic_s", "subscription_id": True},
                     {"type": "basic_s", "subscription_id": 0}, {}):
            self.assertFalse(valid_create_request("basic_s", body))
        self.assertFalse(valid_create_request("unknown", {"type": "unknown", "subscription_id": 17}))
        self.assertFalse(valid_create_request([], {"type": [], "subscription_id": 17}))

    def test_pending_is_not_applied_and_status_codes_are_not_completion(self):
        from ci.router_observation import classify_observation
        pending = self.fixture()
        pending.update(registration_status="unregistered", config_status="pending",
                       config_error_code="ROUTER_NOT_READY", desired_configuration_version=0,
                       applied_configuration_version=0)
        self.assertEqual(classify_observation("basic_s", 17, 200, pending), "pending")
        self.assertEqual(classify_observation("basic_s", 17, 201, self.fixture()), "not_ready")
        self.assertEqual(classify_observation("basic_s", 17, 202, self.fixture()), "not_ready")
        self.assertEqual(classify_observation("basic_s", 17, 503,
                                              {"unavailable_reason": "apply_pending"}), "pending")

    def test_applied_requires_exact_identity_idle_and_positive_equal_versions(self):
        from ci.router_observation import classify_observation
        self.assertEqual(classify_observation("basic_s", 17, 200, self.fixture()), "applied")
        for change in ({"state": "stopped"}, {"state": "starting"}, {"status": "stopping"},
                       {"subscription_id": 18}, {"type": "other"}, {"package": "basic_m"},
                       {"jobs": [{"status": "running"}]}, {"config_error_code": "BROKEN"},
                       {"config_error": "failure"}, {"desired_configuration_version": True},
                       {"applied_configuration_version": 0}, {"applied_configuration_version": 1},
                       {"config_status": "apply_pending"}, {"registration_status": "unregistered"}):
            with self.subTest(change=change):
                row = dict(self.fixture(), **change)
                self.assertNotEqual(classify_observation("basic_s", 17, 200, row), "applied")

    def test_missing_malformed_unknown_and_wrong_request_are_not_ready(self):
        from ci.router_observation import classify_observation
        for row in (None, {}, {"type": "basic"}):
            self.assertEqual(classify_observation("basic_s", 17, 200, row), "not_ready")
        for package, slot in (("unknown", 17), ("basic_s", True), ("basic_s", 0), ([], 17)):
            self.assertNotEqual(classify_observation(package, slot, 200, self.fixture()), "applied")
        bad = dict(self.fixture(), subscription_id=True)
        self.assertEqual(classify_observation("basic_s", 17, 200, bad), "not_ready")
        for status in (200.0, True):
            self.assertEqual(classify_observation("basic_s", 17, status, self.fixture()), "not_ready")
        for field, value in (("config_error", {}), ("config_error_code", 0)):
            malformed = dict(self.fixture(), **{field: value})
            self.assertEqual(classify_observation("basic_s", 17, 200, malformed), "pending")
