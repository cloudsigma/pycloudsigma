"""Exactly one proposed subscription per interactive invocation; never replay."""
import fcntl
import json
import os
import stat
import time
from datetime import timedelta
from contextlib import contextmanager
from dataclasses import asdict

from ci.subscription_plan import (BASE, CAP, FRESH, NETWORK, PRICES, ROUTERS, SKUS, classify,
                                  definition, difference, eligible, fingerprint, instant,
                                  money, need, now, number, singleton, uid, validate_line, window)


@contextmanager
def locked(directory):
    """Pre-provisioned durable private store. Never silently create a new root."""
    need(directory.is_absolute() and directory.resolve(strict=True) == directory)
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        info = os.fstat(fd)
        need(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def record(fd, name, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=fd), 'w') as file:
        json.dump(data, file, sort_keys=True)
        file.flush()
        os.fsync(file.fileno())
    os.fsync(fd)


def read_record(fd, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)) as f:
        info = os.fstat(f.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
             and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1 and info.st_size < 8192)
        from ci.subscription_sdk import strict
        data = strict(f.read())
        need(type(data) is dict)
    return data


def reconcile(api, directory):
    """One inventory pass, no writes, never convert a pending intent to success."""
    with locked(directory) as fd:
        files = set(os.listdir(fd))
        pending = [sku for sku in SKUS if sku + '.intent' in files and sku + '.active' not in files]
        need(len(pending) == 1)
        sku, = pending
        intent = read_record(fd, sku + '.intent')
        need(intent['account'] == api.account and intent['sku'] == sku and intent['origin'] == BASE)
        view = api.read()
        need(view.account == intent['account'])
        if sku + '.accepted' not in files:
            return sku, 'ambiguous-hold'
        accepted = read_record(fd, sku + '.accepted')
        need(accepted['account'] == view.account and accepted['sku'] == sku
             and accepted['intent'] == fingerprint(intent))
        receipt = accepted['receipt']
        row = view.subscriptions.get(number(receipt['id']))
        if not row or identity(row) != receipt or row['resource'] != sku:
            return sku, 'unmatched-hold'
        if row['status'] in ('scheduled', 'inactive', 'pending'):
            return sku, 'pending-hold'
        validate_line(row, sku, intent['price'], intent['request'])
        need(money(row['price']) == money(intent['price']))
        return sku, 'matched-row-only-hold'


def journal(fd, view):
    """Empty/partial markers are holds too. No time-based unlock or deletion."""
    files = set(os.listdir(fd))
    done, requests = set(), {}
    spent = 0
    for sku in SKUS:
        if sku + '.intent' not in files:
            continue
        for suffix in ('intent', 'accepted', 'active'):
            name = sku + '.' + suffix
            need(name in files)
            files.remove(name)
            data = read_record(fd, name)
            need(data['sku'] == sku and data['account'] == view.account)
            if suffix == 'intent':
                need(data['cap'] == str(CAP))
                need(data['origin'] == BASE and data['currency'] == 'EUR')
                request = data['request']
                need(fingerprint(request) == fingerprint(definition(sku, instant(request['start_time']))))
                need(money(data['price']) == PRICES[sku] <= money(data['ceiling']))
                spent += PRICES[sku]
                digest = fingerprint(data)
                grants = {sku, *data['includes']}
            elif suffix == 'accepted':
                need(data['intent'] == digest)
                accepted = data
            else:
                need(data['intent'] == digest and data['result'] == 'active')
                need(data['grants'][sku] == accepted['receipt'])
                need(set(data['grants']) == grants and done.isdisjoint(grants))
                for kind, item in data['grants'].items():
                    row = view.subscriptions.get(number(item['id']))
                    requests[number(item['id'])] = request
                    need(row and all(row[k] in (request[k], request[k][:-1])
                                     for k in ('start_time', 'end_time')))
                    need(row and row['amount'] == 1 and type(row['amount']) is int
                         and money(row['price']) == (PRICES[sku] if kind == sku else 0))
                    need(row and row['uuid'] == uid(item['uuid']) and row['resource'] == kind
                         and row['auto_renew'] is False and row['end_time'] == item['end']
                         and row['canceled_at'] is None and row['descendants'] == []
                         and row['status'] in ('active', 'expired'))
                done.update(grants)
    need(not files)
    need(spent <= CAP)
    return done, requests, spent


class Permit:
    def __init__(self, intent, dispatch_guard=None):
        self.intent = intent
        self.dispatch_guard = dispatch_guard

    def consume(self, account, sku):
        proposal, self.intent = self.intent, None
        need(proposal is not None and proposal['account'] == account and proposal['sku'] == sku)
        body = proposal['request']
        start = instant(body['start_time'])
        need(fingerprint(body) == fingerprint(definition(sku, start)))
        def fresh():
            if self.dispatch_guard is not None:
                need(self.dispatch_guard() is True)
            need(instant(proposal['issued']) <= now() < instant(proposal['deadline']) < start)
        fresh()
        return dict(body), fresh


def proof_data(proof):
    return dict(asdict(proof), sale=sorted(proof.sale), unrelated=sorted(proof.unrelated))


def unchanged(before, after, grants):
    need(before.account == after.account and before.routers == after.routers == [])
    need(all(after.subscriptions.get(k) == row for k, row in before.subscriptions.items()))
    need(all(after.network[k] == before.network[k] for k in NETWORK if k not in grants))
    for key, package in before.packages.items():
        updated = dict(after.packages[key])
        if key in grants:
            updated['subscriptions'] = package['subscriptions']
        need(updated == package)
    for key, value in before.catalogue.items():
        if key != 'packages':
            need(after.catalogue[key] == value)


def identity(row):
    return dict(id=number(row['id']), uuid=uid(row['uuid']), end=row['end_time'])


def confirm(before, after, proof, intent, receipt, requests):
    """Require an exact, independently active grant set, not just an accepted POST."""
    sku, price = intent['sku'], intent['price']
    grants = {sku, *intent['includes']}
    unchanged(before, after, grants)
    need(difference(before.balance, after.balance) == money(price))
    delta = after.subscriptions.keys() - before.subscriptions.keys()
    old = {row['uuid'] for row in before.subscriptions.values()}
    need(len(delta) == len(grants) and {after.subscriptions[k]['resource'] for k in delta} == grants)
    need(number(receipt['id']) in delta)
    requests.update(dict.fromkeys(delta, intent['request']))
    states = classify(after, proof, now(), requests)
    need('hold' not in states.values())
    benefits = proof.includes.get(sku)
    need(type(benefits) is tuple and sorted(benefits) == intent['includes'])
    result = {}
    for key in delta:
        row = after.subscriptions[key]
        kind = row['resource']
        if kind in NETWORK:
            need(proof.slots[kind].bundled is (kind != sku))
        need(states[kind] == 'reuse' and uid(row['uuid']) not in old and number(row['id']) == key)
        expected = price if kind == sku else '0'
        end = validate_line(row, kind, expected, dict(intent['request'], resource=kind))
        need(money(row['price']) == money(expected) and end == instant(intent['request']['end_time']))
        if kind == sku:
            need(key == number(receipt['id']) and row['uuid'] == receipt['uuid']
                 and row['start_time'] == receipt['start_time'])
        result[kind] = identity(row)
    return result


def activation_read(api, start):
    # No POST retry or unbounded polling. One independent read after a short grace.
    remaining = (start - now()).total_seconds()
    need(-90 <= remaining <= 300)
    if remaining > 0:
        time.sleep(remaining + 5)
    need(start <= now() <= start + timedelta(seconds=90))
    result = api.read()
    need(start <= now() <= start + timedelta(seconds=90))
    return result


def run(api, evidence, directory, *, sku=None, ceiling=None, approve=None, display=None,
        accepted=None, dispatch_guard=None, review=None, after_evidence=None):
    """A missing approval callback permits inventory/explicit calculator only."""
    with locked(directory) as fd:
        before = api.read()
        proof = evidence(before)
        done, requests, spent = journal(fd, before)
        states = classify(before, proof, now(), requests)
        if sku is None or sku in done or not eligible(states, sku):
            return states, 'inventory'
        started = now()
        start = window(started)
        request = definition(sku, start)
        need(spent + PRICES[sku] <= CAP)
        quote = singleton(api.quote(dict(request)), sku, ceiling, request, simulated=True)
        deadline = started + FRESH
        need(started <= now() < deadline < start)
        price = quote['price']
        need(money(price) <= money(before.balance))
        if display is not None:
            display(sku, price, quote['end_time'])
        if approve is None:
            return states, 'quoted'
        # Absence of bundle evidence is NOT evidence of no bundles.
        need(sku in proof.sale and not before.routers)
        extras = proof.includes.get(sku)
        need(type(extras) is tuple and len(set(extras)) == len(extras))
        need(not extras or (sku not in NETWORK and set(extras) <= set(NETWORK)))
        need(all(states[key] == 'missing' and key not in done for key in extras))
        need('hold' not in states.values())
        for router in ROUTERS.values():
            if states[router] == 'reuse':
                benefits = proof.includes.get(router)
                need(type(benefits) is tuple and set(benefits) <= set(NETWORK)
                     and len(set(benefits)) == len(benefits) and sku not in benefits)
                need(all(states[k] == 'reuse' and proof.slots[k].bundled for k in benefits))
        intent = dict(account=before.account, origin=BASE, sku=sku, request=dict(request),
                      inventory=before.digest(), evidence=fingerprint(proof_data(proof)),
                      includes=sorted(extras), quote=fingerprint(quote), price=price, currency='EUR',
                      issued=started.isoformat(), prior=str(spent), cap=str(CAP), ceiling=ceiling,
                      end=quote['end_time'], deadline=deadline.isoformat())
        if review is not None:
            intent['review'] = review
        challenge = fingerprint(intent)
        need(approve(dict(intent, request=dict(request), includes=sorted(extras))) == challenge)
        second = api.read()
        verified = evidence(second)
        need(before.digest() == second.digest() == intent['inventory'] and verified == proof
             and fingerprint(proof_data(verified)) == intent['evidence'])
        checked = now()
        need(classify(second, verified, checked, requests) == states and started <= checked < deadline)
        validate_line(quote, sku, ceiling, request, simulated=True)
        need(journal(fd, before) == (done, requests, spent))
        if dispatch_guard is not None:
            need(dispatch_guard() is True)
        record(fd, sku + '.intent', intent)
        status = 'ambiguous'
        try:
            response = api.create(sku, Permit(intent, dispatch_guard))
            status = 'accepted-hold'
            receipt = singleton(response, sku, price, request, receipt=True)
            need(money(receipt['price']) == money(price)
                 and receipt['end_time'] in (intent['end'], request['end_time']))
            record(fd, sku + '.accepted', dict(account=before.account, sku=sku, intent=challenge,
                                               receipt=identity(receipt)))
            if accepted is not None:
                accepted()
            after = activation_read(api, start)
            proof = evidence(after) if after_evidence is None else after_evidence(after, receipt)
            grants = confirm(before, after, proof, intent, receipt, requests)
            states = classify(after, proof, now(), requests)
            record(fd, sku + '.active', dict(account=before.account, sku=sku, intent=challenge,
                                             grants=grants, result='active'))
            return states, 'active'
        except Exception:
            # Keep the intent even if a read-only reconciliation finds no difference.
            return {key: 'hold' for key in SKUS}, status
