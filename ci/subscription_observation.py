"""Pure, non-authorizing observations for already-visible subscription grants.

No I/O, SDK import, account access, or purchase/admission decision belongs here.
"""

from collections.abc import Mapping


_REQUIRED_SLOT = {'id', 'amount', 'used_quantity', 'available_quantity'}


def _integer(value):
    return type(value) is int and value >= 0


def package_slot(link, expected_id, *, status='active'):
    """Return coarse slot state; never return a provider identifier or permission."""
    if not isinstance(link, Mapping) or not isinstance(expected_id, int) or type(expected_id) is not int:
        return 'hold-malformed'
    if not _REQUIRED_SLOT <= set(link):
        return 'hold-malformed'
    if status in ('inactive', 'scheduled'):
        return 'hold-inactive-free-link-do-not-buy' if link.get('available_quantity', 0) else 'hold-not-active'
    if status == 'expired':
        return 'expired-observed-not-order-authority'
    if status != 'active':
        return 'hold-status-unknown'
    if type(link['id']) is not int or link['id'] != expected_id:
        return 'hold-id-join'
    if any(not _integer(link[key]) for key in ('amount', 'used_quantity', 'available_quantity')):
        return 'hold-quantity'
    if link['amount'] != link['used_quantity'] + link['available_quantity']:
        return 'hold-quantity-inconsistent'
    # A current live usable link has 17 fields. Preserve provider variation by
    # not naming undocumented fields, but reject a shape other than observed.
    if len(link) != 17:
        return 'hold-unrecognized-shape'
    if link['available_quantity'] > 0:
        return 'active-usable-observed'
    if link['used_quantity'] > 0:
        return 'active-full-observed'
    return 'hold-empty-quantity'


def network_summary(row):
    """Summary rows omit bundle indicators; never interpret them as standalone."""
    if not isinstance(row, Mapping):
        return 'hold-malformed'
    if 'is_bundled' not in row or 'subscription' not in row:
        return 'detail-required'
    return 'detail-required'


def network_detail(detail, expected_owner, *, child_detail='unseen'):
    """Describe detail evidence conservatively; values/IDs are never returned."""
    if not isinstance(detail, Mapping) or type(expected_owner) is not str:
        return 'hold-malformed'
    owner = detail.get('owner')
    if not isinstance(owner, Mapping) or type(owner.get('uuid')) is not str:
        return 'hold-owner-unknown'
    if owner['uuid'] != expected_owner:
        return 'hold-wrong-owner'
    if type(detail.get('is_bundled')) is not bool:
        return 'hold-bundle-unknown'
    sub = detail.get('subscription')
    if not isinstance(sub, Mapping) or type(sub.get('id')) is not int or type(sub.get('resource_uri')) is not str:
        return 'hold-child-link-unknown'
    if detail.get('grantees') != []:
        return 'hold-grantee-or-unknown'
    if detail.get('server') is not None or detail.get('servers') != []:
        return 'hold-attached-or-unknown'
    pools = detail.get('allocation_pools')
    if not isinstance(pools, list):
        return 'hold-pool-unknown'
    if child_detail not in ('unseen', 'not-found', 'observed'):
        return 'hold-child-state-unknown'
    if detail['is_bundled']:
        # Child 404 and a nonempty pool do not prove missing standalone grants,
        # parent semantics, renewal behavior, isolation, or attachment authority.
        return 'bundled-observed-no-standalone-inference'
    if pools:
        return 'hold-pool-present'
    return 'unbundled-observed-not-authorizing'


def classify_inventory(*, package_links=(), network_rows=(), detail_by_index=None,
                       expected_owner=None, child_states=None):
    """Summarize only supplied observations; lack of visible match is not order permission."""
    if not isinstance(package_links, (list, tuple)) or not isinstance(network_rows, (list, tuple)):
        return {'package': 'hold-malformed', 'network': 'hold-malformed', 'decision': 'no-visible-match-or-hold'}
    details = detail_by_index or {}
    children = child_states or {}
    net = []
    for index, row in enumerate(network_rows):
        if not isinstance(row, Mapping):
            net.append('hold-malformed')
        elif index not in details:
            net.append(network_summary(row))
        else:
            net.append(network_detail(details[index], expected_owner, child_detail=children.get(index, 'unseen')))
    if len(package_links) > 1:
        package = 'hold-duplicate-links'
    elif not package_links:
        package = 'no-visible-match'
    else:
        package = 'present-needs-join'
    return {'package': package, 'network': tuple(net), 'decision': 'observation-only-no-order-authority'}
