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

    def run_checks(self, failures, exit_code, *, routers=()):
        runner = ci_run_live_smoke
        output = io.StringIO()
        client = mock.Mock(spec=['get'])

        def get(path, **kwargs):
            if path in failures:
                raise failures[path]
            if path == '/virtual_routers/' and routers != ():
                return routers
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
        self.assertEqual([item['name'] for item in result['checks']], [
            'profile.get', 'locations.list', 'capabilities.list', 'usage.list',
            'virtual_routers.list'])
        self.assertEqual(result['skipped'], 0)
        for item in result['checks']:
            self.assertLessEqual(set(item), {'name', 'status', 'status_code'})
        self.assertEqual(factory.call_count, 5)
        for call in factory.call_args_list:
            self.assertEqual(call.kwargs['api_endpoint'], 'https://sensitive-endpoint.invalid/')
        self.assertEqual(client.get.call_count, 5)
        self.assertEqual(client.get.call_args_list.count(mock.call(
            '/virtual_routers/', query_params={'limit': 1}, return_list=True, otp=None)), 1)
        return {item['name']: item for item in result['checks']}

    def test_independent_read_failure_still_blocks_lifecycle(self):
        checks = self.run_checks({'/locations/': ci_run_live_smoke.errors.ClientError(
            'sensitive-error', 404, 'sensitive-request')}, 1)
        self.assertEqual(checks['locations.list']['status_code'], 404)
        self.assertEqual(checks['virtual_routers.list']['status'], 'passed')

    def test_modern_failure_is_fatal_without_fallback(self):
        for code in (403, 404, 500):
            checks = self.run_checks({'/virtual_routers/': ci_run_live_smoke.errors.ClientError(
                'sensitive-error', code)}, 1)
            self.assertEqual(checks['virtual_routers.list']['status'], 'failed')
            self.assertEqual(checks['virtual_routers.list']['status_code'], code)

    def test_empty_collection_is_valid(self):
        checks = self.run_checks({}, 0, routers=[])
        self.assertEqual(checks['virtual_routers.list']['status'], 'passed')

    def test_invalid_decoded_collection_is_fatal(self):
        for value in (None, {}, {'objects': []}, [None], ['sensitive']):
            checks = self.run_checks({}, 1, routers=value)
            self.assertEqual(checks['virtual_routers.list']['status'], 'failed')

    def test_transport_failure_and_invalid_http_metadata_are_sanitized(self):
        checks = self.run_checks({
            '/locations/': RuntimeError('sensitive-transport'),
            '/virtual_routers/': ci_run_live_smoke.errors.ClientError(
                'sensitive-error', 'sensitive-status'),
        }, 1)
        for name in ('locations.list', 'virtual_routers.list'):
            self.assertEqual(checks[name], {'name': name, 'status': 'failed'})


if __name__ == '__main__':
    unittest.main()
