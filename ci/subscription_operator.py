"""One independently reviewed NEXT order. No CI or credential discovery."""
from datetime import datetime, timezone
import re

from ci import subscription_once as once
from ci.subscription_campaign import CAMPAIGN
from ci.subscription_plan import (BASE, CAP, NETWORK, PRICES, SKUS, Review, fingerprint,
                                  need, number, project, uid)

SCOPE = 'next:one-unbundled-unit:hold-on-any-extra-allocation'


def candidates(view):
    """Structural joins only: no stock, isolation, benefits or spending authority."""
    need(not view.routers and uid(view.account))
    rows = {}
    for key, row in view.subscriptions.items():
        need(number(row['id']) == key and uid(row['uuid']))
        sku = row['resource']
        # classify() separately checks unrelated rows, expired history and timestamps.
        if sku not in SKUS or row['status'] == 'expired':
            continue
        need(sku not in rows and row['status'] == 'active' and row['canceled_at'] is None
             and row['descendants'] == [] and type(row['amount']) is int and row['amount'] > 0)
        rows[sku] = row

    result = {}
    for sku in SKUS:
        links = (view.network[sku] if sku in NETWORK else view.packages[sku]['subscriptions'])
        if sku not in rows:
            # Standalone or bundled allocations may be absent from subscription listings.
            need(links == [])
            continue
        row = rows[sku]
        need(len(links) == 1)
        target = row['subscribed_object']
        if sku in NETWORK:
            item, = links
            need(item.get('is_bundled') is False and target is not None
                 and item.get('uuid') == target and item.get('owner', {}).get('uuid') == view.account)
            need(item.get('vmware_server') is None and item.get('allocation_pools', []) == []
                 and item.get('servers', []) == [] and item.get('server') is None)
            for k in ('virtual_router', 'router', 'virtual_routers', 'attached_to',
                      'bindings', 'reserved', 'pending', 'shared', 'allocated_to'):
                need(k not in item or item[k] is None or item[k] is False or item[k] == [])
        else:
            need(target is None)
        result[sku] = [row['id'], row['uuid'], target, False]
    return result


def validate(data, account, sku):
    """An independent custodian approves only this private, reviewed snapshot."""
    need(sku in SKUS and type(data) is dict and set(data) == {
        'origin', 'account', 'sku', 'day', 'last', 'price', 'cap', 'inventory',
        'issued', 'until', 'exclusive', 'network_after_grants', 'renew', 'quantity', 'scope',
        'stock', 'isolated', 'includes',
    })
    need(uid(data['account']) == account and data['origin'] == BASE and data['sku'] == sku)
    need(data['day'] == CAMPAIGN.day.isoformat() and data['last'] == CAMPAIGN.last.isoformat())
    need(data['price'] == str(PRICES[sku]) and data['cap'] == str(CAP))
    need(data['exclusive'] is True and data['network_after_grants'] is True
         and data['renew'] is False and type(data['quantity']) is int and data['quantity'] == 1)
    need(data['scope'] == SCOPE and data['stock'] == [sku])
    need(type(data['inventory']) is str and re.fullmatch('[a-f0-9]{64}', data['inventory']))
    isolated = data['isolated']
    need(type(isolated) is dict and isolated.keys() <= set(SKUS) and sku not in isolated)
    # Absence of provider fields never substitutes for the operator's explicit review.
    # No bundled or unreviewed standalone network purchase is admitted in this campaign.
    need(data['includes'] == {key: [] for key in (*isolated, sku)})
    issued, until = data['issued'], data['until']
    need(all(type(v) is int and 10**9 <= v < 10**10 for v in (issued, until)))
    at = once.now()
    need(at.tzinfo == timezone.utc and at.date() == CAMPAIGN.day
         and issued <= at.timestamp() < until <= issued + 300
         and datetime.fromtimestamp(issued, timezone.utc).date() == CAMPAIGN.day)
    return data


def reservation(root, account, sku):
    need(sku in SKUS)
    with once.locked(root) as fd:
        data = once.read_record(fd, sku + '.reservation')
    return validate(data, account, sku)


def reviewed(view, lease, receipt=None):
    """Bind every prior grant to the independent review, plus at most one new receipt."""
    sku = lease['sku']
    need(view.account == lease['account'])
    bindings = candidates(view)
    if receipt is None:
        need(view.digest() == lease['inventory'])
        stock = frozenset(lease['stock'])
    else:
        # Existing bindings must be identical. New identity comes from the actual
        # creation receipt, not the list. confirm() also checks all deltas and billing.
        need(sku in bindings and receipt['resource'] == sku)
        key, identifier, target, bundled = bindings[sku]
        need(key == receipt['id'] and identifier == receipt['uuid'] and bundled is False
             and target == receipt['subscribed_object'])
        stock = frozenset()
    prior = {key: value for key, value in bindings.items() if key != sku}
    need(fingerprint(prior) == fingerprint(lease['isolated']))
    need((sku in bindings) is (receipt is not None))
    includes = {key: tuple(value) for key, value in lease['includes'].items()}
    return project(view, Review(view.account, view.digest(), stock, includes, bindings))


def approved_step(api, directory, sku, *, confirm, reserve, display=None, accepted=None):
    """One interactive invocation. No expiry extension, renewal, batch or automatic retry."""
    need(sku in SKUS and callable(confirm) and callable(reserve) and sum(PRICES.values()) == CAP)
    lease = validate(reserve(), api.account, sku)
    lease_digest = fingerprint(lease)

    def before_send():
        return fingerprint(validate(reserve(), api.account, sku)) == lease_digest

    def authorize(intent):
        need(intent['account'] == api.account and intent['sku'] == sku
             and intent['inventory'] == lease['inventory'] and before_send()
             and intent['request']['auto_renew'] is False and intent['includes'] == []
             and intent['currency'] == 'EUR' and intent['review'] == lease_digest)
        digest = fingerprint(intent)
        need(confirm(intent) == digest and fingerprint(intent) == digest)
        return digest

    return once.run(api, lambda view: reviewed(view, lease), directory, sku=sku,
                    ceiling=str(PRICES[sku]), approve=authorize, display=display,
                    accepted=accepted, dispatch_guard=before_send, review=lease_digest,
                    after_evidence=lambda view, receipt: reviewed(view, lease, receipt))
