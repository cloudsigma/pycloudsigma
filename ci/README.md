# Development closure

`poetry.lock` is the reviewed resolver output, not `dev-requirements.lock`.
After a deliberate dependency change, review the Poetry resolution and wheel
provenance first. From the repository root, using Python 3.11+ (`tomllib`):

```sh
python -I -B ci/generate_dev_closure.py
python -I -B ci/generate_dev_closure.py --check
python -I -B ci/test_generate_dev_closure.py
git diff -- poetry.lock pyproject.toml ci/dev-requirements.lock ci/dev-closure.json
```

Generation runs offline with the standard library. `--check` recomputes both
files without writing, including SHA-256 bindings to the raw project, resolver
lock and generated requirements bytes. Never refresh the JSON digest alone.
The separate installed SDK `requirements-3.*.lock` files are not changed here.

This exporter intentionally supports the current legacy `[tool.poetry]`
dependency layout, Poetry lock format 2.1, numeric versions and CPython
3.10–3.12. It checks Poetry's dependency content hash, direct pins/lower bounds
and graph reachability. It exports all locked wheels (no source archives), not
just those compatible with the generating host. The full development job
installs the same 25-package union everywhere: `pycparser` is needed on CPython
and `typing-extensions` is needed on 3.10. Only the reviewed package and edge
markers are supported. The pre-3.5 backport is outside the matrix.

This is not a resolver, a general marker evaluator or proof of artifact
provenance. Review new marker forms, package counts and target changes before
extending the policy and tests. CI checks the export on 3.12, then installs
with `--only-binary=:all: --require-hashes`, runs `pip check` and verifies the
installed versions and offline development consumers on each target.
