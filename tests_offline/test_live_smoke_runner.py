import contextlib
import io
import json
from unittest import TestCase, mock

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "ci_run_live_smoke", Path(__file__).parents[1] / "ci" / "run_live_smoke.py")
ci_run_live_smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_run_live_smoke)


class LiveSmokeRunnerTests(TestCase):
    def test_shape_is_non_sensitive(self):
        self.assertEqual(ci_run_live_smoke._shape([1, 2]), {
            'type': 'list', 'count': 2})
        self.assertEqual(ci_run_live_smoke._shape({'password': 'secret'}), {
            'type': 'dict', 'key_count': 1})

    def test_missing_credentials_fails_without_network(self):
        output = io.StringIO()
        with mock.patch.object(ci_run_live_smoke, 'USERNAME', None), \
                mock.patch.object(ci_run_live_smoke, 'PASSWORD', None), \
                contextlib.redirect_stdout(output):
            result = ci_run_live_smoke.main()
        self.assertEqual(result, 2)
        decoded = json.loads(output.getvalue())
        self.assertEqual(decoded['error_type'], 'ConfigurationError')
        self.assertNotIn('secret', output.getvalue())

    def run_checks(self, failures, exit_code):
        runner = ci_run_live_smoke
        output = io.StringIO()
        client = mock.Mock(spec=['get'])

        def get(path, **kwargs):
            if path in failures:
                raise failures[path]
            return [{'private': 'sensitive-body'}]

        client.get.side_effect = get
        factory = mock.Mock(return_value=client)
        with mock.patch.multiple(runner, USERNAME='sensitive-user', PASSWORD='sensitive-key',
                                 ENDPOINT='https://sensitive-endpoint.invalid/'), \
                mock.patch.object(runner.resource, 'get_client', return_value=factory), \
                contextlib.redirect_stdout(output):
            self.assertEqual(runner.main(), exit_code)
        self.assertNotIn('sensitive', output.getvalue())
        result = json.loads(output.getvalue())
        self.assertEqual(set(result), {'checks', 'passed', 'skipped', 'failed'})
        self.assertEqual(len(result['checks']), 7)
        for item in result['checks']:
            self.assertLessEqual(set(item), {'name', 'status', 'status_code'})
        self.assertEqual(factory.call_count, 7)
        for call in factory.call_args_list:
            self.assertEqual(call.kwargs['api_endpoint'], 'https://sensitive-endpoint.invalid/')
        for path in ('/virtualrouters/', '/virtual_routers/'):
            self.assertEqual(client.get.call_args_list.count(mock.call(
                path, query_params={'limit': 1}, return_list=True, otp=None)), 1)
        return {item['name']: item for item in result['checks']}

    def test_legacy_failure_not_masked_by_modern_success(self):
        checks = self.run_checks({'/virtualrouters/': ci_run_live_smoke.errors.ClientError(
            'sensitive-error', 404, 'sensitive-request')}, 1)
        self.assertEqual(checks['virtualrouters.list']['status'], 'failed')
        self.assertEqual(checks['virtualrouters.list']['status_code'], 404)
        self.assertEqual(checks['virtual_routers.list']['status'], 'passed')

    def test_modern_failure_not_masked_by_legacy_success(self):
        checks = self.run_checks({'/virtual_routers/': ci_run_live_smoke.errors.ClientError(
            'sensitive-error', 404)}, 1)
        self.assertEqual(checks['virtualrouters.list']['status'], 'passed')
        self.assertEqual(checks['virtual_routers.list']['status'], 'failed')

    def test_only_tunnel_client_404_is_optional(self):
        checks = self.run_checks({'/tunnels/': ci_run_live_smoke.errors.ClientError(
            'sensitive-error', 404)}, 0)
        self.assertEqual(checks['vpn_tunnels.list']['status'], 'skipped')

    def test_tunnel_forbidden_is_fatal(self):
        checks = self.run_checks({'/tunnels/': ci_run_live_smoke.errors.ClientError(
            'sensitive-error', 403)}, 1)
        self.assertEqual(checks['vpn_tunnels.list']['status'], 'failed')

    def test_transport_failure_and_invalid_http_metadata_are_sanitized(self):
        checks = self.run_checks({
            '/virtualrouters/': RuntimeError('sensitive-transport'),
            '/virtual_routers/': ci_run_live_smoke.errors.ClientError(
                'sensitive-error', 'sensitive-status'),
        }, 1)
        for name in ('virtualrouters.list', 'virtual_routers.list'):
            self.assertEqual(checks[name], {'name': name, 'status': 'failed'})


if __name__ == '__main__':
    unittest.main()
