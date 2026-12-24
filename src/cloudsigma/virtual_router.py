"""Customer-facing modern virtual-router helpers.

The legacy :class:`cloudsigma.resource.VirtualRouters` resource targets the
historical ``/virtualrouters/`` endpoint.  Current Turlo documentation uses
``/virtual_routers/`` and stores IPsec tunnels inside a router configuration.
This module keeps that route distinct and leaves the response object
unchanged; callers can use :meth:`ResourceBase.get` when they need fields not
yet modelled by the SDK.
"""

from __future__ import absolute_import

import re
from uuid import UUID

from cloudsigma.resource import ResourceBase


def _editable_copy(value):
    """Copy a JSON definition without echoing unchanged write-only values."""
    if isinstance(value, dict):
        return {key: _editable_copy(item) for key, item in value.items()
                if key not in ('password', 'pre_shared_key', 'preshared_key', 'private_key')}
    if isinstance(value, list):
        return [_editable_copy(item) for item in value]
    return value


class VirtualRouter(ResourceBase):
    """Read and operate on the documented ``virtual_routers`` resource.

    ``get`` and the inherited collection methods return the provider response
    using the SDK's normal envelope unwrapping.  Scoped action bodies are
    passed through unchanged so additions to the provider contract do not get
    silently discarded by the SDK.
    """

    resource_name = 'virtual_routers'

    def _router_url(self, virtual_router_uuid):
        if (not isinstance(virtual_router_uuid, str)
                or not re.fullmatch(r'[a-zA-Z0-9_-]+', virtual_router_uuid)):
            raise ValueError('expected a single router identifier')
        return self._get_url() + virtual_router_uuid + '/'

    def packages(self, *, otp=None):
        """Read the account's package catalogue and subscription slots."""
        return self.c.get_raw(self._get_url() + 'packages/', otp=otp)

    def resource_profile(self, virtual_router_uuid, *, otp=None):
        """Read the effective resource profile; this does not resize a router."""
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'resource-profile/', otp=otp)

    def service_capabilities(self, virtual_router_uuid, *, otp=None):
        """Read this router's effective feature support and limits."""
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'service-capabilities/', otp=otp)

    def _router_action(self, virtual_router_uuid, action, data, *, otp=None):
        # Keep top-level operation IDs even if the response also has objects.
        return self.c.post_raw(self._router_url(virtual_router_uuid) + 'action/', data,
                               query_params={'do': action}, otp=otp)

    def start(self, virtual_router_uuid, *, otp=None):
        """Request startup. Acceptance does not imply readiness."""
        return self._router_action(virtual_router_uuid, 'start', {}, otp=otp)

    def stop(self, virtual_router_uuid, *, otp=None):
        """Request a stop. Wait for it to finish before starting or deleting."""
        return self._router_action(virtual_router_uuid, 'stop', {}, otp=otp)

    def bind_subscription(self, virtual_router_uuid, subscription_id, *,
                          expected_workflow_revision, otp=None):
        """Bind an eligible subscription using the current workflow revision."""
        if type(subscription_id) is not int or type(expected_workflow_revision) is not int:
            raise ValueError('subscription_id and expected_workflow_revision must be integers')
        return self._router_action(virtual_router_uuid, 'bind_subscription', {
            'subscription_id': subscription_id,
            'expected_workflow_revision': expected_workflow_revision,
        }, otp=otp)

    def ha_status(self, virtual_router_uuid, *, otp=None):
        """Read HA state and operation history for the logical router."""
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'ha/', otp=otp)

    def reconcile_ha(self, virtual_router_uuid, *, request_uuid, operation_uuid, otp=None):
        """Recheck a blocked operation using its exact ID and a fresh request ID."""
        for value in (request_uuid, operation_uuid):
            if not isinstance(value, str):
                raise ValueError('expected UUID strings')
            UUID(value)
        return self.c.post_raw(self._router_url(virtual_router_uuid) + 'ha/', {
            'action': 'reconcile', 'request_uuid': request_uuid,
            'operation_uuid': operation_uuid,
        }, otp=otp)

    @staticmethod
    def prepare_update(router):
        """Copy a full single-router GET into an editable, version-guarded PUT body.

        Edit the returned configuration, then call update with the same router
        ID. Never use a partial projection. This does not fetch, merge or save.
        """
        if (not isinstance(router, dict) or not isinstance(router.get('type'), str)
                or not router['type'] or not isinstance(router.get('configuration'), dict)
                or not router['configuration']):
            raise ValueError('expected a full router with type and configuration')
        version = router.get('desired_configuration_version')
        if type(version) is not int or version < 0:
            raise ValueError('expected a non-negative integer desired_configuration_version')
        return {'type': router['type'], 'configuration': _editable_copy(router['configuration']),
                'desired_configuration_version': version}

    def create_definition(self, data, query_params=None, *, otp=None):
        """Create a router from the documented bare configuration body."""
        if not isinstance(data, dict):
            raise TypeError('router definition must be a mapping')
        return self.c.post(self._get_url(), data, return_list=False,
                           query_params=query_params or {}, otp=otp)

    @staticmethod
    def _tunnels_from_router(router):
        """Validate and return ``configuration.vpn.tunnels`` from a GET.

        This deliberately validates only the documented container shape.  The
        provider owns tunnel field evolution (including write-only and native
        fields), so each tunnel mapping is returned verbatim.
        """
        if not isinstance(router, dict):
            raise ValueError('virtual router response must be an object')
        configuration = router.get('configuration')
        if not isinstance(configuration, dict):
            raise ValueError('virtual router response lacks configuration')
        vpn = configuration.get('vpn')
        if not isinstance(vpn, dict):
            raise ValueError('virtual router configuration lacks vpn')
        tunnels = vpn.get('tunnels')
        if not isinstance(tunnels, list):
            raise ValueError('virtual router vpn.tunnels must be a list')
        if any(not isinstance(tunnel, dict) for tunnel in tunnels):
            raise ValueError('virtual router vpn.tunnels entries must be objects')
        return tunnels

    def list_tunnels(self, virtual_router_uuid, *, otp=None):
        """Read a router and return its configured IPsec tunnel mappings.

        The provider has no supported public tunnel collection GET in the
        legacy ``/tunnels/`` resource.  Tunnel discovery therefore belongs to
        the modern router representation and is a single read of
        ``/virtual_routers/{uuid}/``.
        """
        return self._tunnels_from_router(self.get(virtual_router_uuid, otp=otp))

    def add_ipsec_tunnel(self, virtual_router_uuid, data, *, otp=None):
        """Submit the documented ``add_ipsec_tunnel`` scoped action."""
        return self._action(virtual_router_uuid, 'add_ipsec_tunnel', data,
                            otp=otp)

    def edit_ipsec_tunnel(self, virtual_router_uuid, data, *, otp=None):
        """Submit the documented secret-preserving edit action."""
        return self._action(virtual_router_uuid, 'edit_ipsec_tunnel', data,
                            otp=otp)

    def remove_ipsec_tunnel(self, virtual_router_uuid, data, *, otp=None):
        """Submit the documented ``remove_ipsec_tunnel`` scoped action."""
        return self._action(virtual_router_uuid, 'remove_ipsec_tunnel', data,
                            otp=otp)

    def ipsec_capabilities(self, virtual_router_uuid, *, otp=None):
        """Read appliance-derived native IPsec capabilities."""
        url = self._get_url() + virtual_router_uuid + '/ipsec/capabilities/'
        return self.c.get(url, return_list=False, otp=otp)

    def ipsec_status(self, virtual_router_uuid, *, otp=None):
        """Read the router's current IPsec status counters."""
        url = self._get_url() + virtual_router_uuid + '/ipsec/status/'
        return self.c.get(url, return_list=False, otp=otp)
