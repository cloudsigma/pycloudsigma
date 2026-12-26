"""Pure, non-authorizing observations for already-visible subscription grants.

No I/O, SDK import, account access, or purchase/admission decision belongs here.
"""

from collections.abc import Mapping
from datetime import datetime
import ipaddress
from uuid import UUID


_SLOT_FIELDS = {
    'id', 'resource', 'auto_renew', 'usable', 'policy_bound', 'bind_on_create',
    'unavailable_reason', 'offering', 'features', 'control_policy', 'bandwidth',
    'resource_profile', 'limits', 'amount', 'used_quantity', 'available_quantity',
    'end_time',
}
_IP_SUMMARY = {'owner', 'resource_uri', 'uuid', 'alias_attachment_count',
               'alias_servers', 'server', 'virtual_router', 'vmware_server'}
_VLAN_SUMMARY = {'owner', 'resource_uri', 'uuid', 'virtual_routers'}
_DETAIL_COMMON = {'allocation_pools', 'grantees', 'is_bundled', 'meta', 'permissions',
                  'subscription', 'tags'}
_IP_DETAIL = _IP_SUMMARY | _DETAIL_COMMON | {'gateway', 'nameservers', 'netmask'}
_VLAN_DETAIL = _VLAN_SUMMARY | _DETAIL_COMMON | {'bottom_vlan_tag', 'servers'}
_RESOURCE_OFFERING = {'vrouter_basic_s': 'basic_s', 'vrouter_basic_m': 'basic_m',
                      'vrouter_basic_l': 'basic_l'}


def _integer(value, *, positive=False):
    return type(value) is int and (value > 0 if positive else value >= 0)


def _canonical_uuid(value):
    if type(value) is not str:
        return False
    try:
        key = UUID(value)
    except ValueError:
        return False
    return key.int != 0 and str(key) == value


def _canonical_uri(value, path):
    if type(value) is not str:
        return False
    return value in ('/api/2.0/' + path, 'https://next.cloudsigma.com/api/2.0/' + path)


def _owner_uri(value, owner):
    return type(value) is str and value in (
        '/api/2.0/user/' + owner + '/', '/api/2.0/users/' + owner + '/',
        'https://next.cloudsigma.com/api/2.0/user/' + owner + '/',
        'https://next.cloudsigma.com/api/2.0/users/' + owner + '/')


def _expiry(value):
    if type(value) is not str:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def package_slot(link, expected_id, *, status=None, expected_resource=None, expected_end=None):
    """Return coarse slot state; never return a provider identifier or permission."""
    if (not isinstance(link, Mapping) or not _integer(expected_id, positive=True)
            or set(link) != _SLOT_FIELDS):
        return 'hold-malformed'
    if type(link['id']) is not int or link['id'] <= 0 or link['id'] != expected_id:
        return 'hold-id-join'
    if status not in ('active', 'inactive', 'scheduled', 'expired'):
        return 'hold-status-unknown'
    if type(link['resource']) is not str or not link['resource']:
        return 'hold-malformed'
    if expected_resource is not None and link['resource'] != expected_resource:
        return 'hold-resource-mismatch'
    if link['resource'] not in _RESOURCE_OFFERING:
        return 'hold-resource-unknown'
    if link['offering'] != _RESOURCE_OFFERING[link['resource']]:
        return 'hold-offering-mismatch'
    if (type(link['auto_renew']) is not bool or type(link['usable']) is not bool
            or type(link['policy_bound']) is not bool or type(link['bind_on_create']) is not bool
            or (link['unavailable_reason'] is not None and type(link['unavailable_reason']) is not str)
            or type(link['offering']) is not str or not link['offering']
            or any(type(link[k]) is not dict for k in
                   ('features', 'control_policy', 'bandwidth', 'resource_profile', 'limits'))
            or not _expiry(link['end_time'])):
        return 'hold-malformed'
    if expected_end is not None:
        if not _expiry(expected_end):
            return 'hold-expiry-unknown'
        expected = datetime.fromisoformat(expected_end.replace('Z', '+00:00'))
        observed = datetime.fromisoformat(link['end_time'].replace('Z', '+00:00'))
        if observed != expected.replace(microsecond=(expected.microsecond // 1000) * 1000):
            return 'hold-expiry-mismatch'
    if link['usable'] is not True or link['policy_bound'] is not True or link['bind_on_create'] is not True:
        return 'hold-unusable-or-unavailable'
    if link['unavailable_reason'] not in ('', None):
        return 'hold-unusable-or-unavailable'
    if any(not _integer(link[key]) for key in ('amount', 'used_quantity', 'available_quantity')):
        return 'hold-quantity'
    if link['amount'] != link['used_quantity'] + link['available_quantity']:
        return 'hold-quantity-inconsistent'
    if status in ('inactive', 'scheduled'):
        return 'hold-inactive-free-link-do-not-buy' if link['available_quantity'] else 'hold-not-active'
    if status == 'expired':
        return 'expired-observed-not-order-authority'
    if link['available_quantity'] > 0:
        return 'active-usable-observed'
    if link['used_quantity'] > 0:
        return 'active-full-observed'
    return 'hold-empty-quantity'


def _network_shape(row, kind):
    return isinstance(row, Mapping) and set(row) == (_IP_SUMMARY if kind == 'ip' else _VLAN_SUMMARY)


def _network_identity(row, kind, owner):
    if not _network_shape(row, kind):
        return False
    if not isinstance(row['owner'], Mapping) or set(row['owner']) != {'resource_uri', 'uuid'}:
        return False
    if not _canonical_uuid(owner) or row['owner']['uuid'] != owner:
        return False
    if not _owner_uri(row['owner']['resource_uri'], owner):
        return False
    if type(row['uuid']) is not str or not row['uuid']:
        return False
    if kind == 'ip':
        try:
            if str(ipaddress.IPv4Address(row['uuid'])) != row['uuid']:
                return False
        except ValueError:
            return False
    elif not _canonical_uuid(row['uuid']):
        return False
    if not _canonical_uri(row['resource_uri'], kind + 's/' + row['uuid'] + '/'):
        return False
    if kind == 'ip':
        return (row['server'] is None and row['vmware_server'] is None
                and row['virtual_router'] is None and row['alias_servers'] == []
                and _integer(row['alias_attachment_count']) and row['alias_attachment_count'] == 0)
    return row['virtual_routers'] == []


def network_summary(row):
    """Summary rows omit bundle indicators; never interpret them as standalone."""
    if not isinstance(row, Mapping):
        return 'hold-malformed'
    return 'detail-required'


def network_detail(detail, expected_owner, *, kind, summary=None, child_detail='unseen', visible_ids=()):
    """Describe identity-bound detail evidence conservatively; never return identifiers."""
    if kind not in ('ip', 'vlan') or not isinstance(detail, Mapping) or type(expected_owner) is not str:
        return 'hold-malformed'
    expected_fields = _IP_DETAIL if kind == 'ip' else _VLAN_DETAIL
    if set(detail) != expected_fields:
        return 'hold-malformed'
    if summary is not None:
        if not _network_identity(summary, kind, expected_owner):
            return 'hold-summary-identity'
        if any(detail.get(k) != summary.get(k) for k in summary):
            return 'hold-detail-identity'
    if not _network_identity({k: detail[k] for k in (_IP_SUMMARY if kind == 'ip' else _VLAN_SUMMARY)}, kind, expected_owner):
        return 'hold-owner-or-location'
    if type(detail['is_bundled']) is not bool:
        return 'hold-bundle-unknown'
    sub = detail['subscription']
    if (not isinstance(sub, Mapping) or set(sub) != {'id', 'resource_uri'}
            or not _integer(sub['id'], positive=True)
            or not _canonical_uri(sub['resource_uri'], f"subscriptions/{sub['id']}/")):
        return 'hold-child-link-unknown'
    if sub['id'] in visible_ids:
        return 'hold-child-visible-or-duplicate'
    if detail['grantees'] != []:
        return 'hold-grantee-or-unknown'
    if kind == 'ip':
        if type(detail['gateway']) is not str or type(detail['nameservers']) is not list or type(detail['netmask']) is not int:
            return 'hold-ip-malformed'
        if not 0 <= detail['netmask'] <= 32:
            return 'hold-ip-malformed'
    else:
        if detail['servers'] != [] or detail['bottom_vlan_tag'] is not None:
            return 'hold-attached-or-unknown'
        if detail['virtual_routers'] != []:
            return 'hold-attached-or-unknown'
    pools = detail['allocation_pools']
    if type(pools) is not list or len(pools) != 1:
        return 'hold-pool-unknown'
    pool = pools[0]
    if (not isinstance(pool, Mapping) or set(pool) != {'id', 'name', 'description'}
            or type(pool['id']) is not str or not pool['id']
            or type(pool['name']) is not str or not pool['name']
            or type(pool['description']) is not str):
        return 'hold-pool-malformed'
    if detail['meta'] != {} or detail['tags'] != [] or detail['permissions'] != []:
        return 'hold-detail-extra-or-unknown'
    if child_detail not in ('unseen', 'not-found', 'observed'):
        return 'hold-child-state-unknown'
    if detail['is_bundled']:
        return 'bundled-observed-no-standalone-inference'
    return 'unbundled-observed-not-authorizing'


def classify_inventory(*, package_links=(), network_rows=(), detail_by_index=None,
                       expected_owner=None, child_states=None, expected_resource=None):
    """Summarize supplied records; detail joins use canonical identity, never position."""
    if not isinstance(package_links, (list, tuple)) or not isinstance(network_rows, (list, tuple)):
        return {'package': 'hold-malformed', 'network': 'hold-malformed', 'decision': 'observation-only-no-order-authority'}
    details = detail_by_index or {}
    children = child_states or {}
    if not isinstance(details, Mapping) or not isinstance(children, Mapping):
        return {'package': 'hold-malformed', 'network': 'hold-malformed', 'decision': 'observation-only-no-order-authority'}
    if len(package_links) > 1:
        package = 'hold-duplicate-links'
    elif not package_links:
        package = 'no-visible-match'
    else:
        package = 'present-needs-join'
    net = []
    seen = set()
    seen_children = set()
    for row in network_rows:
        if not isinstance(row, Mapping):
            net.append('hold-malformed')
            continue
        kind = 'ip' if set(row) == _IP_SUMMARY else 'vlan' if set(row) == _VLAN_SUMMARY else None
        if kind is None or expected_owner is None or not _network_identity(row, kind, expected_owner):
            net.append('hold-malformed')
            continue
        identity = (kind, row['uuid'])
        if identity in seen:
            net.append('hold-duplicate')
            continue
        seen.add(identity)
        detail = details.get(row['resource_uri'])
        if detail is None:
            net.append(network_summary(row))
            continue
        state = network_detail(detail, expected_owner, kind=kind, summary=row,
                               child_detail=children.get(row['resource_uri'], 'unseen'),
                               visible_ids=seen_children)
        if isinstance(detail, Mapping):
            child = detail.get('subscription')
            if isinstance(child, Mapping) and type(child.get('id')) is int:
                seen_children.add(child['id'])
        net.append(state)
    return {'package': package, 'network': tuple(net), 'decision': 'observation-only-no-order-authority'}
