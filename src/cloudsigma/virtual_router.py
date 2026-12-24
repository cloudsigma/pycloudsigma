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
from datetime import datetime
from uuid import UUID

from cloudsigma.errors import ApiClientError
from cloudsigma.resource import ResourceBase
from cloudsigma.router_exports import download, event_query


def _check_version(version):
    if type(version) is not int or version < 0:
        raise ValueError('expected a non-negative integer desired_configuration_version')


def _check_uuid(value):
    if not isinstance(value, str):
        raise ValueError('expected a UUID string')
    UUID(value)


def _check_name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{2,63}', value):
        raise ValueError('invalid mapping name or OpenVPN username')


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

    def list_backups(self, virtual_router_uuid, *, otp=None):
        """List saved configuration backups, preserving the response envelope."""
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'backups/', otp=otp)

    def create_backup(self, virtual_router_uuid, name, *, request_id,
                      desired_configuration_version, otp=None):
        """Create a configuration backup with a fresh caller-generated request UUID."""
        _check_uuid(request_id)
        _check_version(desired_configuration_version)
        return self._router_action(virtual_router_uuid, 'create_backup', {
            'name': name, 'request_id': request_id,
            'desired_configuration_version': desired_configuration_version,
        }, otp=otp)

    def restore_backup(self, virtual_router_uuid, backup_uuid, *,
                       desired_configuration_version, otp=None):
        """Submit a restore; retain the returned safety backup ID and verify apply."""
        _check_uuid(backup_uuid)
        _check_version(desired_configuration_version)
        return self._router_action(virtual_router_uuid, 'restore_backup', {
            'backup_uuid': backup_uuid,
            'desired_configuration_version': desired_configuration_version,
        }, otp=otp)

    def delete_backup(self, virtual_router_uuid, backup_uuid, *, otp=None):
        """Delete one listed configuration backup, not the router."""
        _check_uuid(backup_uuid)
        return self._router_action(virtual_router_uuid, 'delete_backup', {
            'backup_uuid': backup_uuid,
        }, otp=otp)

    def policy_objects(self, virtual_router_uuid, *, otp=None):
        """Read the reusable policy object catalogue and its bindings."""
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'policy-objects/', otp=otp)

    def edit_policy_objects(self, virtual_router_uuid, operation, *,
                            desired_configuration_version, otp=None, **fields):
        """Submit one create, replace, clone, import, delete or bindings operation."""
        _check_version(desired_configuration_version)
        required = {
            'create': {'object'}, 'replace': {'object_uuid', 'object'},
            'clone': {'object_uuid', 'name'}, 'import': {'catalogue'},
            'delete': {'object_uuids'}, 'bindings': {'bindings'},
        }
        if required.get(operation) != set(fields) or any(v is None for v in fields.values()):
            raise ValueError('unsupported policy operation or incorrect fields')
        if 'object' in fields and not isinstance(fields['object'], dict):
            raise ValueError('expected a policy object')
        if operation == 'create' and 'uuid' in fields['object']:
            raise ValueError('policy object UUID is assigned on creation')
        if 'object_uuid' in fields:
            _check_uuid(fields['object_uuid'])
        if operation == 'delete':
            if not isinstance(fields['object_uuids'], list) or not fields['object_uuids']:
                raise ValueError('expected a non-empty list of object UUIDs')
            for value in fields['object_uuids']:
                _check_uuid(value)
        return self._router_action(virtual_router_uuid, 'edit_policy_objects', {
            'operation': operation, 'desired_configuration_version': desired_configuration_version,
            **fields,
        }, otp=otp)

    def add_nat_address_forward(self, virtual_router_uuid, name, *, external_address,
                                target_address, otp=None):
        """Add or update a named address mapping and enable NAT/address forwarding."""
        _check_name(name)
        return self._router_action(virtual_router_uuid, 'add_nat_address_forward', {
            'name': name, 'external_address': external_address, 'target_address': target_address,
        }, otp=otp)

    def remove_nat_address_forward(self, virtual_router_uuid, name, *, otp=None):
        """Remove a single address mapping by name."""
        _check_name(name)
        return self._router_action(virtual_router_uuid, 'remove_nat_address_forward',
                                   {'name': name}, otp=otp)

    def add_openvpn_user(self, virtual_router_uuid, username, *, password, otp=None):
        """Create a managed user or rotate that user's write-only password."""
        _check_name(username)
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise ValueError('expected a password of 12 to 256 characters')
        try:
            return self._router_action(virtual_router_uuid, 'add_openvpn_user', {
                'username': username, 'password': password,
            }, otp=otp)
        except ApiClientError as exc:
            # A provider validation error might echo the submitted password.
            error = exc._redacted('OpenVPN user request failed', password)
        raise error from None

    def remove_openvpn_user(self, virtual_router_uuid, username, *, otp=None):
        """Remove one managed OpenVPN user."""
        _check_name(username)
        return self._router_action(virtual_router_uuid, 'remove_openvpn_user',
                                   {'username': username}, otp=otp)

    def routing_status(self, virtual_router_uuid, *, otp=None):
        """Read running routing state."""
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'routing/status/', otp=otp)

    def application_catalogue(self, virtual_router_uuid, *, otp=None):
        """Read the router's application control catalogue."""
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'application-catalogue/', otp=otp)

    def domain_filtering_report(self, virtual_router_uuid, *, otp=None):
        """Read the domain filtering report without changing policy."""
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'domain-filtering/report/', otp=otp)

    def traffic_reporting(self, virtual_router_uuid, *, otp=None):
        """Read retention settings, including the revision for the next update."""
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'traffic-reporting/', otp=otp)

    def update_traffic_reporting(self, virtual_router_uuid, *, expected_revision, enabled,
                                 retention_days, max_events, otp=None):
        """Replace reporting settings once. A 409 requires a fresh read and review."""
        if (type(expected_revision) is not int or expected_revision < 0 or type(enabled) is not bool
                or type(retention_days) is not int or not 1 <= retention_days <= 30
                or type(max_events) is not int or not 1000 <= max_events <= 100000):
            raise ValueError('invalid traffic reporting settings')
        return self.c.put(self._router_url(virtual_router_uuid) + 'traffic-reporting/', {
            'expected_revision': expected_revision, 'enabled': enabled,
            'retention_days': retention_days, 'max_events': max_events,
        }, otp=otp)

    def traffic_summary(self, virtual_router_uuid, *, since=None, until=None, top=10, otp=None):
        """Summarize retained traffic, optionally between zoned ISO 8601 timestamps."""
        if type(top) is not int or not 1 <= top <= 50:
            raise ValueError('top must be an integer from 1 to 50')
        params = {'top': top}
        for key, value in (('since', since), ('until', until)):
            if value is not None:
                if (not isinstance(value, str) or datetime.fromisoformat(
                        value.removesuffix('Z') + ('+00:00' if value.endswith('Z') else '')
                ).tzinfo is None):
                    raise ValueError('expected ISO 8601 timestamp with timezone')
                params[key] = value
        return self.c.get_raw(self._router_url(virtual_router_uuid) + 'traffic-reporting/summary/',
                              query_params=params, otp=otp)

    def traffic_events(self, virtual_router_uuid, *, after=0, limit=200, source=None,
                       application=None, action=None, otp=None):
        """Read one JSON page without unwrapping events or discarding gap metadata."""
        params = event_query(after, limit, source, application, action, 'json')
        page = self.c.get_raw(self._router_url(virtual_router_uuid) + 'traffic-reporting/events/',
                              query_params=params, otp=otp)
        if (not isinstance(page, dict) or type(page.get('has_more')) is not bool
                or type(page.get('next_cursor')) is not int or page['next_cursor'] < after
                or (page['has_more'] and page['next_cursor'] == after)):
            raise ApiClientError('invalid traffic event cursor')
        return page

    def export_traffic_events(self, virtual_router_uuid, *, format, max_bytes, after=0, limit=200,
                              source=None, application=None, action=None, otp=None):
        """Download one CSV or NDJSON page and return a TrafficExport with gap counters."""
        if format not in ('csv', 'ndjson'):
            raise ValueError('expected csv or ndjson')
        params = event_query(after, limit, source, application, action, format)
        return download(self.c, self._router_url(virtual_router_uuid) + 'traffic-reporting/events/',
                        format, max_bytes, otp, params)

    def download_openvpn_profile(self, virtual_router_uuid, *, max_bytes, otp=None):
        """Return private OpenVPN client profile bytes. Never log or share them."""
        return download(self.c, self._router_url(virtual_router_uuid) + 'openvpn/profile/',
                        'profile', max_bytes, otp)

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
        _check_version(version)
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
