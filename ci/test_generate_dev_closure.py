"""Exercise the isolated exporter CLI against synthetic inputs only."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PROJECT = '''[tool.poetry.dependencies]
python = ">=3.10,<3.15"
[tool.poetry.dev-dependencies]
demo-pkg = "1.2"
'''
CONTENT = hashlib.sha256(b'{"dependencies": {"python": ">=3.10,<3.15"}, "dev-dependencies": '
                         b'{"demo-pkg": "1.2"}, "extras": null, "source": null}').hexdigest()
HEADER = f'''[metadata]
lock-version = "2.1"
python-versions = ">=3.10,<3.15"
content-hash = "{CONTENT}"
'''
PACKAGE = f'''[[package]]
name = "Demo_Pkg"
version = "1.2"
groups = ["dev"]
optional = false
files = [
    {{file="demo_pkg-1.2-py3-none-any.whl", hash="sha256:{'b'*64}"}},
    {{file="demo_pkg-1.2.tar.gz", hash="sha256:{'c'*64}"}},
    {{file="demo_pkg-1.2-py2-none-any.whl", hash="sha256:{'a'*64}"}},
]
'''


class ExportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        ci = root / 'ci'
        ci.mkdir()
        self.script = ci / 'generate_dev_closure.py'
        shutil.copyfile(Path(__file__).with_name(self.script.name), self.script)
        self.lock = root / 'poetry.lock'
        self.project = root / 'pyproject.toml'
        self.requirements = ci / 'dev-requirements.lock'
        self.manifest = ci / 'dev-closure.json'
        self.project.write_text(PROJECT)
        self.lock.write_text(HEADER + PACKAGE)

    def invoke(self, *args, success=True):
        result = subprocess.run([sys.executable, '-I', '-B', self.script, *args],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        return result.stderr

    def test_sorted_wheels_only_and_bound_inputs(self):
        self.invoke()
        content = self.requirements.read_text().splitlines()
        self.assertEqual(content[2:], ['demo-pkg==1.2 \\', '    --hash=sha256:' + 'a'*64 + ' \\',
                                       '    --hash=sha256:' + 'b'*64])
        expected = {str(p.relative_to(self.lock.parent)): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in (self.lock, self.project, self.requirements)}
        self.assertEqual(json.loads(self.manifest.read_text()),
                         {'inputs': expected, 'packages': {'demo-pkg': '1.2'}})
        self.invoke('--check')

    def test_check_does_not_create_or_repair_outputs(self):
        self.invoke('--check', success=False)
        self.assertFalse(self.requirements.exists())
        self.assertFalse(self.manifest.exists())
        for path in (self.requirements, self.manifest, self.project, self.lock):
            with self.subTest(path=path):
                self.invoke()
                path.write_bytes(path.read_bytes() + b'\n')
                before = [p.read_bytes() for p in (self.requirements, self.manifest)]
                self.assertIn('drift', self.invoke('--check', success=False))
                self.assertEqual(before, [p.read_bytes() for p in (self.requirements, self.manifest)])

    def test_reject_ambiguous_or_incomplete_lock_before_writing(self):
        for invalid in (
            PACKAGE.replace('sha256:', 'md5:'), PACKAGE.replace('b'*64, '0'*63),
            PACKAGE.replace('b'*64, 'g'*64), PACKAGE.replace('hash=', 'missing='),
            PACKAGE.replace('b'*64, 'a'*64), PACKAGE.replace('py2-', 'py3-'),
            PACKAGE.replace('1.2', '1.3'), PACKAGE.replace('.whl', '.tar.gz'), PACKAGE.replace('1.2-py2', '1.3-py2'),
            PACKAGE + PACKAGE.replace('Demo_Pkg', 'demo-pkg'),
            PACKAGE + 'markers = "unknown"', PACKAGE.replace('false', 'true'),
            PACKAGE + '\n[package.dependencies]\nother = "*"',
            PACKAGE + '\n[package.dependencies]\nother = {markers="unknown", version="*"}',
            PACKAGE + PACKAGE.replace('Demo_Pkg', 'unused').replace('demo_pkg', 'unused'),
        ):
            with self.subTest(invalid=invalid):
                self.lock.write_text(HEADER + invalid)
                self.invoke(success=False)
                self.assertFalse(self.requirements.exists())
                self.assertFalse(self.manifest.exists())

    def test_stale_poetry_input(self):
        self.project.write_text(PROJECT.replace('1.2', '1.3'))
        self.assertIn('content hash', self.invoke(success=False))


if __name__ == '__main__':
    unittest.main()
