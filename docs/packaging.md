# SDK packaging and interpreter qualification

For **3.0.0**, follow the [wheel installation instructions](../README.md#install)
for normal use. To build from source, use the matching `v3.0.0` tag.
The commands below are for maintainers and contributors.

`src/cloudsigma/version.py` is authoritative. Both `cloudsigma.__version__`
and the setuptools backend use it without importing the SDK at build time.
Poetry requires a static mirror in `[tool.poetry].version`; CI checks that
mirror against the source, both archives and the installed SDK. No TOML
parser is added to the build or runtime requirements.

For an approved version change, set `__version__` to the canonical PEP 440
version, copy that value to the Poetry mirror, and run these from the root
with Python 3.11+ (the generator uses `tomllib`):

```sh
python -I -B ci/generate_dev_closure.py
python -I -B ci/generate_dev_closure.py --check
git diff -- src/cloudsigma/version.py pyproject.toml ci/dev-closure.json ci/dev-requirements.lock
```

A version-only change should update the project input digest, not resolved
packages or hashes. Review the diff and run both CI matrices before release.
Do not publish from a qualification build.

## Reproduce the offline workflow

Start in a clean checkout and fresh virtual environment on a supported Linux
x86-64 interpreter. Substitute its minor version for 3.12 below.

```sh
python -m pip --isolated install --index-url https://pypi.org/simple --require-hashes -r ci/requirements-3.12.lock
python -m build --no-isolation --wheel . --outdir direct-dist
python -m build --no-isolation . --outdir sdk-dist
python -m pip --isolated install --no-index --no-deps sdk-dist/*.whl
python -m pip --isolated check
CLOUDSIGMA_CONFIG=/dev/null python -I -B ci/test_package.py
python -I -B ci/run_offline.py
```

The second build makes an sdist, then builds its wheel from that archive.
Tests compare every wheel member (not ZIP timestamps), check the source and
wheel inventories and verify the README, metadata and runtime requirements.
The SDK contains only the `cloudsigma` Python modules. Templates under
`src/testing` were never in either artifact. Review source and README for
sensitive data before publication; file allowlists cannot detect embedded secrets.

## Python 3.13 and 3.14 assessment (2026-12-24)

Support remains CPython 3.10–3.12. On Linux x86-64, repeat this download-only
probe with `3.13` and `3.14` to see why the existing lock cannot be reused:

```sh
python -m pip --isolated download --index-url https://pypi.org/simple --only-binary=:all: --no-deps --python-version 3.13 --require-hashes -r ci/requirements-3.12.lock --dest probe
```

Both targets selected different `charset-normalizer==3.5.2` wheels (cp313,
cp314) rejected by the cp312 hash. Separately probing `simplejson==3.19.3`
selected a cp313 wheel and a pure Python wheel for 3.14. These are artifact
selection results, **not** evidence of runtime incompatibility or passing
interpreter tests. Neither target has a reviewed SDK lock or installed-suite
result here. Before widening support, qualify each target's wheel hashes,
review the Poetry resolution and exporter policy, extend both CI matrices,
and pass the archive, installed SDK and development checks on actual target
interpreters. Do not remove hashes or relax the current pins to test a new target.
