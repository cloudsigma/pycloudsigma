"""Check both build paths and the installed SDK, not a source-tree import."""
from email.parser import Parser
from importlib.metadata import distribution
from pathlib import Path
from runpy import run_path
import tarfile
import unittest
from zipfile import ZipFile

import cloudsigma
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
import tomli

ROOT = Path(__file__).resolve().parents[1]
VERSION = run_path(str(ROOT / 'src/cloudsigma/version.py'))['__version__']
NAME = f'cloudsigma-{VERSION}'
POETRY = tomli.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['tool']['poetry']
MODULES = {f'cloudsigma/{p.name}': p.read_bytes() for p in (ROOT / 'src/cloudsigma').glob('*.py')}


class PackageTest(unittest.TestCase):
    def test_version_and_import(self):
        installed = distribution('cloudsigma')
        self.assertEqual(POETRY['version'], VERSION)
        self.assertEqual(installed.version, VERSION)
        self.assertEqual(cloudsigma.__version__, VERSION)
        self.assertEqual(Path(cloudsigma.__file__), installed.locate_file('cloudsigma/__init__.py'))
        self.assertIn('site-packages', Path(cloudsigma.__file__).parts)

    def check_metadata(self, raw):
        metadata = Parser().parsestr(raw.decode('utf-8'))
        self.assertEqual(metadata['Name'], 'cloudsigma')
        self.assertEqual(metadata['Version'], VERSION)
        self.assertEqual(metadata['Summary'], POETRY['description'])
        self.assertEqual(metadata['License'], POETRY['license'])
        self.assertEqual(metadata['Project-URL'], 'Documentation, ' + POETRY['documentation'])
        self.assertCountEqual(metadata.get_all('Classifier'), POETRY['classifiers'])
        supported = SpecifierSet('>=3.10,<3.13')
        self.assertEqual(SpecifierSet(POETRY['dependencies']['python']), supported)
        self.assertEqual(SpecifierSet(metadata['Requires-Python']), supported)
        expected = (ROOT / 'requirements.txt').read_text(encoding='utf-8').splitlines()
        self.assertCountEqual(map(Requirement, metadata.get_all('Requires-Dist')), map(Requirement, expected))
        self.assertEqual(metadata['Description-Content-Type'], 'text/markdown')
        self.assertEqual(metadata.get_payload().strip(), (ROOT / 'README.md').read_text(encoding='utf-8').strip())

    def test_sdist(self):
        files = {'LICENSE', 'MANIFEST.in', 'README.md', 'pyproject.toml', 'requirements.txt', 'setup.py'}
        files.update('src/' + path for path in MODULES)
        generated = {'setup.cfg', 'PKG-INFO'}
        generated.update('src/cloudsigma.egg-info/' + name for name in (
            'PKG-INFO', 'SOURCES.txt', 'dependency_links.txt', 'requires.txt', 'top_level.txt'))
        with tarfile.open(ROOT / 'sdk-dist' / f'{NAME}.tar.gz') as archive:
            self.assertCountEqual([m.name for m in archive if not m.isdir()],
                                  [f'{NAME}/{p}' for p in files | generated])
            for path in files | generated:
                member = archive.getmember(f'{NAME}/{path}')
                self.assertTrue(member.isfile(), path)
                content = archive.extractfile(member).read()
                if path in files:
                    self.assertEqual(content, (ROOT / path).read_bytes(), path)
                if path == 'PKG-INFO':
                    self.check_metadata(content)

    def test_wheel_from_sdist_matches_direct_build(self):
        info = NAME + '.dist-info/'
        expected = set(MODULES) | {info + p for p in ('LICENSE', 'METADATA', 'RECORD', 'WHEEL', 'top_level.txt')}
        filename = NAME + '-py3-none-any.whl'
        with ZipFile(ROOT / 'sdk-dist' / filename) as rebuilt, ZipFile(ROOT / 'direct-dist' / filename) as direct:
            for archive in (rebuilt, direct):
                self.assertCountEqual(archive.namelist(), expected)
            for path in expected:
                self.assertEqual(rebuilt.read(path), direct.read(path), path)
            for path, data in MODULES.items():
                self.assertEqual(rebuilt.read(path), data, path)
            self.assertEqual(rebuilt.read(info + 'LICENSE'), (ROOT / 'LICENSE').read_bytes())
            self.check_metadata(rebuilt.read(info + 'METADATA'))


if __name__ == '__main__':
    unittest.main()
