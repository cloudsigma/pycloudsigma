"""Offline exporter for this repository's Poetry 2.1 lock (Python 3.11+)."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = 'ci/dev-requirements.lock'
MANIFEST = 'ci/dev-closure.json'
PYTHON = '>=3.10,<3.15'
# The development job installs the union on every supported CPython, not a
# projection onto whichever interpreter happens to run this script.
PACKAGE_MARKERS = {
    'pycparser': 'implementation_name != "PyPy"',
    'typing-extensions': 'python_version == "3.10"',
}
EDGE_MARKERS = {
    ('cffi', 'pycparser'): PACKAGE_MARKERS['pycparser'],
    ('cryptography', 'cffi'): 'platform_python_implementation != "PyPy"',
    ('cryptography', 'typing-extensions'): 'python_full_version < "3.11.0"',
    ('pynacl', 'cffi'): 'platform_python_implementation != "PyPy" and python_version >= "3.9"',
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(name):
    if not re.fullmatch(r'[A-Za-z0-9]+(?:[._-]+[A-Za-z0-9]+)*', name):
        raise ValueError(f'invalid package name: {name!r}')
    return re.sub(r'[._-]+', '-', name.lower())


def wheel_hashes(package, name, version):
    wheels = []
    files = set()
    hashes = set()
    for record in package['files']:
        filename, value = record['file'], record['hash']
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', value):
            raise ValueError(f'invalid SHA-256 for {filename}')
        if filename in files or value in hashes:
            raise ValueError(f'duplicate artifact for {name}')
        files.add(filename)
        hashes.add(value)
        if filename.endswith('.tar.gz'):
            continue
        match = re.fullmatch(r'([A-Za-z0-9_.]+)-([0-9.]+)(?:-[0-9]\w*)?'
                             r'(?:-[A-Za-z0-9_.]+){3}\.whl', filename)
        if not match or canonical(match[1]) != name or match[2] != version:
            raise ValueError(f'unexpected wheel for {name}=={version}: {filename}')
        wheels.append(value)
    if not wheels:
        raise ValueError(f'no wheels for {name}')
    return sorted(wheels)


def project_roots(project, metadata, versions):
    poetry = project['tool']['poetry']
    if ('project' in project or 'dependency-groups' in project or
            {'source', 'extras', 'group'} & poetry.keys() or
            metadata['lock-version'] != '2.1' or metadata['python-versions'] != PYTHON or
            poetry['dependencies']['python'] != PYTHON):
        raise ValueError('unsupported project or Poetry lock format/targets')
    # Poetry's legacy [tool.poetry] content hash, including absent keys.
    inputs = {key: poetry.get(key) for key in ('dependencies', 'dev-dependencies', 'source', 'extras')}
    if digest(json.dumps(inputs, sort_keys=True).encode()) != metadata['content-hash']:
        raise ValueError('stale poetry.lock: dependency content hash mismatch')
    roots = set()
    for section in ('dependencies', 'dev-dependencies'):
        declared = set()
        for raw, spec in poetry[section].items():
            if raw == 'python' or (raw == 'backports.ssl-match-hostname' and
                                   spec == {'version': '>=3.4.0.2', 'python': '<3.5'}):
                continue
            if not isinstance(spec, str):
                raise ValueError(f'unsupported project constraint: {raw}')
            name = canonical(raw)
            if name in declared or name not in versions:
                raise ValueError(f'duplicate or missing project dependency: {name}')
            declared.add(name)
            # This project uses exact numeric pins and simple lower bounds only.
            if spec.startswith('>='):
                minimum = spec[2:]
                if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)*', minimum):
                    raise ValueError(f'unsupported lower bound: {spec}')
                current = tuple(map(int, versions[name].split('.')))
                bound = tuple(map(int, minimum.split('.')))
                if current + (0,) * len(bound) < bound + (0,) * len(current):
                    raise ValueError(f'unsatisfied lower bound: {name}')
            elif spec != versions[name]:
                raise ValueError(f'unsupported or mismatched pin: {name}')
            roots.add(name)
    return roots


def dependencies(name, package):
    allowed = {'name', 'version', 'description', 'optional', 'python-versions', 'groups',
               'markers', 'files', 'dependencies', 'extras'}
    if (package.keys() - allowed or package['optional'] is not False or
            package['groups'] not in (['main'], ['dev'], ['main', 'dev']) or
            package.get('markers') != PACKAGE_MARKERS.get(name)):
        raise ValueError(f'unsupported package or marker: {name}')
    edges = set()
    for raw, spec in package.get('dependencies', {}).items():
        child = canonical(raw)
        marker = EDGE_MARKERS.get((name, child))
        if marker is not None:
            if not isinstance(spec, dict) or set(spec) != {'version', 'markers'} or spec['markers'] != marker:
                raise ValueError(f'unsupported dependency marker: {name} -> {child}')
        elif not isinstance(spec, str):
            raise ValueError(f'unsupported dependency: {name} -> {child}')
        if child in edges:
            raise ValueError(f'duplicate dependency: {name} -> {child}')
        edges.add(child)
    return edges


def generate():
    sources = {path: (ROOT / path).read_bytes() for path in ('poetry.lock', 'pyproject.toml')}
    lock = tomllib.loads(sources['poetry.lock'].decode())
    versions, graph, lines = {}, {}, {}
    for package in lock['package']:
        name, version = canonical(package['name']), package['version']
        if name in versions or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)*', version):
            raise ValueError(f'duplicate package or unsupported version: {name}')
        versions[name] = version
        graph[name] = dependencies(name, package)
        hashes = wheel_hashes(package, name, version)
        lines[name] = f'{name}=={version}' + ''.join(f' \\\n    --hash={value}' for value in hashes)

    project = tomllib.loads(sources['pyproject.toml'].decode())
    pending = project_roots(project, lock['metadata'], versions)
    seen = set()
    while pending:
        name = pending.pop()
        if name not in graph:
            raise ValueError(f'missing locked dependency: {name}')
        seen.add(name)
        pending.update(graph[name] - seen)
    if not seen or seen != graph.keys():
        raise ValueError('empty or unreachable locked packages')
    header = ('# Exact full Poetry development closure; generated from poetry.lock.\n'
              '# Wheels only; pip --require-hashes rejects undeclared dependencies.\n')
    sources[REQUIREMENTS] = (header + ''.join(lines[key] + '\n' for key in sorted(lines))).encode()
    binding = {'inputs': {path: digest(data) for path, data in sources.items()}, 'packages': versions}
    return {REQUIREMENTS: sources[REQUIREMENTS],
            MANIFEST: (json.dumps(binding, indent=2, sort_keys=True) + '\n').encode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='fail on drift without writing')
    args = parser.parse_args()
    try:
        failed = False
        for path, expected in generate().items():
            target = ROOT / path
            if args.check:
                if not target.is_file() or target.read_bytes() != expected:
                    print(f'development closure drift: {path}', file=sys.stderr)
                    failed = True
            else:
                target.write_bytes(expected)
        return int(failed)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        sys.exit(f'invalid development closure: {error}')


if __name__ == '__main__':
    sys.exit(main())
