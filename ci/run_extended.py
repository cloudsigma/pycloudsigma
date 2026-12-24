"""Run only the separately reviewed extended suite against the installed SDK."""
import sys


class NetworkDenied(PermissionError):
    pass


def deny_network(event, args):
    if event.startswith('socket.'):
        raise NetworkDenied('offline network denied')


# Prove the hook itself denied construction before loading the SDK or test code.
sys.addaudithook(deny_network)
import socket  # noqa: E402

try:
    socket.socket()
except NetworkDenied:
    pass
else:
    raise RuntimeError('socket guard failed')

import os  # noqa: E402
import unittest  # noqa: E402
from collections import Counter  # noqa: E402
from importlib.metadata import distribution  # noqa: E402
from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ROSTER = ROOT / 'ci' / 'extended-tests.txt'


def test_ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from test_ids(test)
        else:
            yield test.id()


def check_ids(stage, ids, expected):
    counts = Counter(ids)
    missing = sorted(expected - counts.keys())
    extra = sorted(counts.keys() - expected)
    duplicates = sorted(key for key, n in counts.items() if n > 1)
    if missing or extra or duplicates:
        raise SystemExit(f'{stage}: missing={missing}, extra={extra}, duplicates={duplicates}')


class Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = []

    def addSuccess(self, test):
        self.passed.append(test.id())
        super().addSuccess(test)


def main():
    if len(sys.argv) != 1:
        raise SystemExit('usage: python -I -B ci/run_extended.py')
    os.environ['CLOUDSIGMA_CONFIG'] = os.devnull
    os.environ['PATH'] = os.pathsep.join((str(Path(sys.executable).parent), '/usr/bin', '/bin'))
    import cloudsigma

    sdk = Path(cloudsigma.__file__).resolve()
    installed = distribution('cloudsigma').locate_file('cloudsigma/__init__.py').resolve()
    if 'site-packages' not in sdk.parts or sdk != installed:
        raise SystemExit('must test the installed wheel')
    print(f'Socket guard verified; installed SDK: {sdk}', flush=True)
    lines = ROSTER.read_text(encoding='utf-8').splitlines()
    if not lines or any(not line or line.strip() != line for line in lines):
        raise SystemExit('expected one test ID per line in a nonempty roster')
    expected = set(lines)
    check_ids('roster', lines, expected)
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suite = loader.discover(str(ROOT / 'tests_extended'))
    if loader.errors:
        raise SystemExit('\n'.join(loader.errors))
    check_ids('discovery', test_ids(suite), expected)
    result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
    if (not result.wasSuccessful() or result.skipped or result.expectedFailures
            or result.unexpectedSuccesses or result.testsRun != len(expected)):
        raise SystemExit('extended suite must run and pass every reviewed test')
    check_ids('successes', result.passed, expected)


if __name__ == '__main__':
    main()
