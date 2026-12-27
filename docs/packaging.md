# SDK packaging and interpreter qualification

SDK 3.1.3 targets CloudSigma API 2.0 and CPython **3.10–3.14**. It is a
fresh packaging release of the 3.1.2 SDK source, with the same SDK
functionality and dependencies. Both [PyPI distributions](https://pypi.org/project/cloudsigma/3.1.3/#files)
match the [signed GitHub release](https://github.com/cloudsigma/pycloudsigma/releases/tag/v3.1.3). The 3.1.2 wheel
is the rollback baseline; use the verified release asset and SHA-256
instructions in the [README](../README.md#install).
The older 3.0.0 wheel
supports CPython 3.10–3.12 only. The
historical PyPI 2.0.0 wheels are legacy 2.x distributions, not v3 install or
rollback artifacts. The commands below are for maintainers and contributors.

`src/cloudsigma/version.py` is authoritative. Both `cloudsigma.__version__`
and the setuptools backend use it without importing the SDK at build time.
Poetry requires a static mirror in `[tool.poetry].version`; CI checks that
mirror against the source, both archives and the installed SDK. No TOML
parser is added to the build or runtime requirements.

For a version change, set `__version__` to the canonical PEP 440 version,
copy that value to the Poetry mirror, and run these from the root
with Python 3.11+ (the generator uses `tomllib`):

```sh
python -I -B ci/generate_dev_closure.py
python -I -B ci/generate_dev_closure.py --check
git diff -- src/cloudsigma/version.py pyproject.toml ci/dev-closure.json ci/dev-requirements.lock
```

A version-only change should update the project input digest, not resolved
packages or hashes. This version change updates only that input digest in the
generated closure file. Review the diff and run both CI matrices on the exact
source selected for release. A qualification build is not a publication step.

## Reproduce the offline workflow

Start in a clean checkout and fresh virtual environment on a supported Linux
x86-64 interpreter. Substitute its minor version for 3.12 below.

```sh
python -m pip --isolated install --index-url https://pypi.org/simple --only-binary=:all: --require-hashes -r ci/requirements-3.12.lock
python -m build --no-isolation --wheel . --outdir direct-dist
python -m build --no-isolation . --outdir sdk-dist
python -m pip --isolated install --no-index --no-deps sdk-dist/*.whl
python -m pip --isolated check
CLOUDSIGMA_CONFIG=/dev/null python -I -B ci/test_package.py
python -I -B ci/test_release_pypi.py
python -I -B ci/run_offline.py
python -I -B ci/run_extended.py
python -I -B ci/run_subscription_tests.py
python -I -B ci/run_router_lifecycle.py
python -I -B examples/readiness_offline.py
```

Every SDK matrix target runs the original 507 tests and then the separate
[extended suite](field-contracts.md#run-and-extend) against the installed SDK.
Both deny Python socket operations; review the exact extended test IDs before
changing the roster. The typed offline example above is a manual smoke check.

The second build makes an sdist, then builds its wheel from that archive.
Tests compare every wheel member (not ZIP timestamps), check the source and
wheel inventories and verify the README, metadata and runtime requirements.
The SDK contains only the `cloudsigma` Python modules. Templates under
`src/testing` were never in either artifact. Review source and README for
sensitive data before publication; file allowlists cannot detect embedded secrets.

## Python 3.13 and 3.14 qualification (2026-12-24)

The **3.1.3** source target is **CPython 3.10–3.14**. The v3.0.0 wheel and
tag require `>=3.10,<3.13`; do not override that restriction. Qualification
must be tied to the exact source revision and artifacts under consideration.

Before the extended suite was integrated, on Linux x86-64 standard GIL builds of CPython 3.12.3 (regression),
3.13.18 and 3.14.11 passed
both build paths, all three package checks, all 507 guarded installed-wheel
tests and the separate [development checks](../ci/README.md). Each used a
fresh SDK environment and a different fresh development environment, with
binary-only hash-locked installs and `pip check`. The offline export matched
and all four generator tests passed on each. Both CI matrices cover all five
minors; review their results again on the exact revision before release.

### Reviewing a new SDK lock

A cp312 artifact hash does not authorize a cp313 or cp314 wheel. Select files
on the actual target interpreter in a disposable environment, for example
from the repository root with a new empty scratch directory `$tmp`:

```sh
cut -d' ' -f1 ci/requirements-3.12.lock > "$tmp/pins.txt"
python -m pip --isolated download --only-binary=:all: --no-deps \
  --index-url https://pypi.org/simple -r "$tmp/pins.txt" --dest "$tmp/wheels"
sha256sum "$tmp"/wheels/*.whl
```

This is **selection only**, not an install. Check one wheel per exact pin:
match its top-level metadata, filename, size and SHA-256 to a non-yanked
wheel at `https://pypi.org/pypi/<name>/<version>/json`. Review the resulting
per-minor lock, then install it with full dependency checking as above.
All 19 pins stayed fixed for these targets. Only `charset-normalizer`,
`simplejson` and `tomli` hashes changed from 3.12. All three use cp313
wheels on 3.13; 3.14 uses cp314 for `charset-normalizer` and pure Python
wheels for the other two. These locks do not qualify free-threaded builds,
other operating systems or other architectures.

## Upgrade, migration and rollback

For an application already using the v3.1.2 wheel, first test the 3.1.3
upgrade in a fresh virtual environment; never replace the environment used by
the running application during rehearsal. Keep the existing application and
pinned v3.1.2 dependencies available for rollback. The legacy PyPI 2.0.0 wheels
are not v3 and cannot be used to install or upgrade this SDK.

```sh
python3.12 -m venv .venv-3.1-rehearsal
. .venv-3.1-rehearsal/bin/activate
python -m pip install ./cloudsigma-3.1.3-py3-none-any.whl
python -m pip check
```

The example uses a downloaded wheel. For an index installation, replace the
install command with `python -m pip install 'cloudsigma==3.1.3'`. Before migration, review
[MIGRATION-3.md](../MIGRATION-3.md), especially the retired router bindings,
transport policy and upload restrictions. Do not use Python 2 or Python 3
older than 3.10 for v3; 3.0.0's wheel remains limited to Python 3.10–3.12.
SDK 3.1.3 targets 3.10–3.14. Verify the exact wheel and its supported
interpreter metadata before installation.

To roll back from 3.1.3, stop writes, reconcile outstanding operations,
restore the previous application and its pinned v3.1.2 dependencies, then
verify the restored environment. Use the exact release wheel and checksum
instructions in the [README](../README.md#install). Rolling back software does not reverse API calls.

## Verified 3.1.3 artifacts

The signed `v3.1.3` tag points to `b2607c8d94bf4c1b4b1cd99210c0a632e96e4e16`.
Check the files you downloaded before installing. With both files in the
current directory, run:

```sh
sha256sum --check <<'SHA256'
b3f5039bc357024d6a72d0a1f28b63e6a67573920cbb95eda517a768f3cedd44  cloudsigma-3.1.3-py3-none-any.whl
2b78faaa1a38451d1e3f75bf32bb13a86cb576305816f54dcf1ad1d3f2a5d8f1  cloudsigma-3.1.3.tar.gz
SHA256
```

The [wheel provenance](https://pypi.org/integrity/cloudsigma/3.1.3/cloudsigma-3.1.3-py3-none-any.whl/provenance) and
[source provenance](https://pypi.org/integrity/cloudsigma/3.1.3/cloudsigma-3.1.3.tar.gz/provenance) refer to separate
publication runs. Both were verified against `cloudsigma/pycloudsigma`.
The index install, downloaded wheel and build from the downloaded archive
passed independent clean-environment checks on CPython 3.12.3. These checks
are separate from the 3.10–3.14 CI matrix.

## Release qualification and verification

Before promotion, verify the source revision and qualification evidence.
Record the verified source revision, qualification results, and SHA-256
checksums in release notes; the two release assets are the reviewed wheel and
sdist. Do not add a checksum-file third asset. After any publication, verify
the two files and hashes, provenance, index metadata, and a clean supported
interpreter installation with `pip check` before documenting that publication
or presenting install commands as a live public path.

Document upgrade and rollback from the v3.1.2 baseline, separately explain
the 2.x migration path, and give a rollback procedure that restores the prior
application and pinned dependencies without suggesting that API writes can be
reversed. Retain the migration guide's historical note that Python 2 and
earlier Python 3 versions are no longer supported, as well as the README's
PyPI 2.0.0 legacy advice; do not imply those versions are SDK 3.1.3.

Stop promotion if any required 3.10–3.14 qualification or cleanup gate is
missing, if release authority or signing is unresolved, if an artifact/hash
differs, or if the API 2.0 compatibility claim is not supported by the final
checks. The route/evidence ledger is incomplete, live operation coverage is
partial, and router-live availability or provisioning is not claimed. CI-only
fixtures do not change those limits. Requalify from scratch for any new
source revision selected for release; a local rehearsal is not proof of
publication or PyPI availability.
