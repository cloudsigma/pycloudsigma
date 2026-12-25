"""Separate no-spend suite. Import run_extended first for its tested socket guard."""
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_extended as checks  # noqa: E402
from importlib.metadata import distribution  # noqa: E402
import unittest  # noqa: E402


def main():
    if len(sys.argv) != 1 or not sys.flags.isolated or sys.flags.optimize:
        raise SystemExit('usage: python -IB ci/run_subscription_tests.py')
    os.environ['CLOUDSIGMA_CONFIG'] = os.devnull
    import cloudsigma
    sdk = Path(cloudsigma.__file__).resolve()
    if ('site-packages' not in sdk.parts or
            sdk != distribution('cloudsigma').locate_file('cloudsigma/__init__.py').resolve()):
        raise SystemExit('installed SDK required')
    print(f'Socket guard verified; installed SDK: {sdk}', flush=True)
    roster = (checks.ROOT / 'ci' / 'subscription-tests.txt').read_text().splitlines()
    if not roster or any(not row or row.strip() != row for row in roster):
        raise SystemExit('empty or malformed subscription roster')
    expected = set(roster)
    checks.check_ids('roster', roster, expected)
    sys.path.insert(0, str(checks.ROOT))
    suite = unittest.TestLoader().discover(str(checks.ROOT / 'tests_extended'), 'subscription_cases.py')
    checks.check_ids('discovery', checks.test_ids(suite), expected)
    result = unittest.TextTestRunner(verbosity=2, resultclass=checks.Result).run(suite)
    if not result.wasSuccessful() or result.testsRun != len(expected):
        raise SystemExit('subscription tests failed')
    checks.check_ids('successes', result.passed, expected)


if __name__ == '__main__':
    main()
