# Developing Beanie

This page is for people who change Beanie itself. It shows how to set up the project, run the tests and the checks, and build the documentation.

Please follow the [code of conduct](code-of-conduct.md).

## Set up

You need Python 3.11 or newer, a Rust toolchain (to build `beanie-core`), and a MongoDB server.

=== "Linux / macOS"

    ```shell
    git clone <the repository url>
    cd beanie
    python -m venv .venv
    source .venv/bin/activate
    pip install ./rust
    pip install -e ".[test]"
    pre-commit install
    ```

=== "Windows"

    ```powershell
    git clone <the repository url>
    cd beanie
    python -m venv .venv
    .venv\Scripts\activate
    pip install ./rust
    pip install -e ".[test]"
    pre-commit install
    ```

`pip install ./rust` builds and installs the native `beanie-core` package from `rust/` (or run `maturin develop --release` from `rust/`, see [Native core](../odm/native-core.md#build-from-source)). `pip install -e ".[test]"` installs Beanie from your folder, with everything the tests need. `pre-commit install` makes git run the code checks before each commit.

## Run the tests

The tests need a MongoDB server. By default they connect to `mongodb://localhost:27017/beanie_db`. To use another server, set the environment variable `MONGODB_DSN`:

```shell
export MONGODB_DSN="mongodb://localhost:27017/beanie_db"
pytest
```

Tests that use transactions need a MongoDB replica set. CI starts one. A plain server is not enough for them.

Some other tests need more than a plain server. They skip themselves when it is missing:

| Tests | What they need |
|---|---|
| Distributed cache (`tests/cache`) | Redis, Valkey and Memcached. Set `REDIS_URL`, `VALKEY_URL`, `MEMCACHED_HOST` and `MEMCACHED_PORT` if they are not on the default ports. |
| Search and vector search | The Docker image `mongodb/mongodb-atlas-local`. |
| Automated embedding | A real Atlas cluster. Set `BEANIE_ATLAS_URI` to its connection string. |

The settings of the test run are in `pyproject.toml`:

- Warnings are errors. A test fails when your code raises a warning.
- Async tests run without extra marks, `asyncio_mode` is `auto`.
- Coverage is not measured by default (tracing makes every run slower). Add `--cov=beanie` when you need it:

```shell
pytest --cov=beanie
```

### Coverage per package

The rule is at least 95 percent for every package, lines and branches together, and no `pragma: no cover`. The packages are the folders of `beanie/` (including the folded notebook kernel under `beanie/notebook/`) and the modules directly in `beanie/` (one group, `beanie (root)`).

The CI job `coverage-check` combines the coverage data of all test jobs and runs `tests/ci/coverage_check.py`. The floor of every package is in `tests/ci/coverage_floors.json`; floors only go up. To run the check on your own data:

```shell
coverage combine
coverage json -o coverage.json
python -m tests.ci.coverage_check coverage.json
python -m tests.ci.coverage_check coverage.json --update   # raise the floors
```

The kernel of the notebook container runs on Linux only. The worker of the kernel is started by the supervisor with a cleaned environment, so a worker that runs as a child process is not measured; its code is measured by the tests that run it in the test process (`tests/notebook/test_kernel_output.py`, `tests/notebook/test_supervisor.py`, and `tests/admin/test_notebook_kernel_protocol.py`). On Windows or macOS run the tests of the kernel in a Linux container to see the same numbers as the CI.

### Run the tests fast

- Most of the time of a test is the fixtures, not the test, and they are cheap now: the garbage collector skips what existed at collection time, and the tests of `tests/odm` empty only the collections that a test wrote to (all of them after a failure).
- The check for a client left open (the garbage collector runs and an unclosed client fails the run) has two modes. `pytest` (same as `--gc-mode=module`) checks once after each test module and is fast; a leak is reported on the last test of its module. `pytest --gc-mode=test` checks after every test, so a leak is reported on the test that made it; it is slower (on `tests/odm`, 777 s against 123 s). CI runs `--gc-mode=test`. If a module reports a leak, run it again with `--gc-mode=test` to find the test.
- A test that takes seconds for its own work (a real browser, a child process, a container, a long wait) has the marker `slow`. Leave them out of a quick run:

```shell
pytest -m "not slow"
```

- To run on several processes, install the test extra (it has `pytest-xdist`) and give each worker its own database; the name of the database gets the worker id (`beanie_db_gw0`):

```shell
pytest -n 4 --dist loadgroup -m "not slow"
```

The tests in `tests/queue` and `tests/notebook` use a database or a port that is not per worker, so with `--dist loadgroup` they all run on one worker. Two runs against one server at the same time need different `MONGODB_DB_NAME` values.

Add a test for every change. Put tests next to the tests of the same area, for example `tests/odm/query/` for queries. Write the test before the code when you can, and run it to see it fail.

## Code checks

`pre-commit` runs these checks on the files of each commit:

- `ruff` finds problems and fixes what it can.
- `ruff format` formats the code. The line length is 79.
- `mypy` checks types in `beanie` and in `tests/ci`.
- `no-internal-dirs` (`scripts/check_no_internal_dirs.sh`) blocks committing internal-only directories.
- `vendored-licenses` (`scripts/scan_licenses.py --only-vendored`) verifies `third_party/vendored.json` against vendored assets.

To run all checks on all files:

```shell
pre-commit run --all-files
```

CI runs `mypy` and `pyright` too (the job `type-check`): `pyright` reads `beanie`, `tests/typing` and `tests/ci`. CI does not run `ruff` or `pre-commit`; run `pre-commit` locally before opening a pull request.

Fix a finding by changing the code. Do not silence it with an ignore comment.

## Licenses of dependencies

A dependency with a license that Beanie may not use must not get in. The
scanner `scripts/scan_licenses.py` reads the license of every installed
package from its metadata and compares it with the policy:

- `scripts/licenses/license-policy.toml` is the policy as data: the licenses that are allowed,
  the ones that are forbidden, and the ones that need a decision for each case.
  The policy is maintained in `scripts/licenses/license-policy.toml`, and changes to these lists
  require maintainer approval.
- `scripts/licenses/license-exceptions.toml` holds the exceptions. Maintainer approval is
  required to sign an entry (`approved_by`). An exception is for one package, a
  range of versions and one license, it rests on the text of the license that
  somebody read (the address of the file on a tag, its SHA256, the day it was
  read) and it has a date when it must be looked at again. AGPL and SSPL can
  never be an exception.
- `scripts/licenses/license-baseline.toml` holds the packages that are `pending`: the license
  is only in a clear classifier (for example MIT License), so the text of the
  license must be read within 30 days. The command `--write-baseline` writes
  the dates.

The scanner fails on a forbidden license, on a license it cannot read
(UNKNOWN, an unclear classifier, a classifier that contradicts the License
field) and on a license that changed since the previous report. It warns on
"needs a decision". A `pending` package is a warning on a branch; with
`--release` (the release workflow) it fails, and it fails when its term of 30
days has ended. An expression `A OR B` is fine when one part is allowed, `A AND B`
only when every part is. The profile `tools` is for what we only run as a
program (the `test`, `doc` and `ci` extras): a report, not a gate. It fails
only on AGPL, SSPL, proprietary licenses and on a package without a license
that the code in `beanie/` imports.

To scan the extras the way CI does, make a clean environment and scan it:

```shell
python -m venv target
target/bin/pip install ./rust ".[admin,admin-chat]"
python scripts/scan_licenses.py --python target/bin/python --profile runtime
```

The table is printed. `--report-md` and `--report-json` write it to files, and
`--previous report.json` fails when a license changed since that report. CI
does the same for every group of extras (`.github/workflows/licenses.yml`) and
keeps the table of each run as an artifact. A new or changed dependency needs
the check of its license against the policy and a look at the vulnerability
list on osv.dev.

The wheel also carries files of other people that are not Python packages
(htmx, fonts, icons). `third_party/vendored.json` is the one record of them:
every file of the package that is not a `.py` or `.html` file has a record
with its source, version, SPDX license, license file and SHA256 (a text file is
hashed with LF line ends). The scanner reads it:

```shell
python scripts/scan_licenses.py --only-vendored
```

A new file under `beanie/` without a record fails. A changed file fails until its record is updated on purpose (the source, the license and the hash of the new file). The license of a record follows the same policy as the packages. CI runs the check in the job `vendored`.

## Rules for code

- Write docstrings for new public code. The API reference is made from docstrings.
- Keep the supported versions: Python 3.11 to 3.15 and Pydantic 2.7 and newer (CI checks 2.7, 2.9, 2.11, 2.12 and the latest). Any undocumented Pydantic behavior that Beanie relies on must be covered by a contract test under `tests/odm/`. Do not use syntax or functions that are newer.
- CI runs the tests on MongoDB 6.0, 7.0 and 8.0. 6.0 is the oldest server v3 supports. A feature that needs a newer server than 6.0 must skip itself on older ones.
- An error caused by the user's input or setup must derive from `BeanieError` (in `beanie/exceptions`), and also from the matching builtin when callers may already catch it, for example `class UsageError(BeanieError, ValueError, TypeError)` (which `QueryError` inherits from). Plain `ValueError`, `RuntimeError` and `TypeError` are for bugs in the code. `tests/odm/errors/test_contract_exception_tree.py` fails on a plain one in `beanie/_odm`.
- Do not change the process that Beanie runs in. Outside the entry point of a command and the processes that Beanie starts itself, no code calls `os.umask`, `os.chdir`, `logging.basicConfig`, `signal.signal`, changes `sys.path`, `os.environ`, `sys.modules`, the warning filters or the level of a shared logger. A test (`tests/ci/test_no_global_process_effects.py`) scans the code; a place with a reason is listed in it with the reason.
- A module-level container that holds state between two inits is registered with `beanie._odm.process_state.register(name, clear)` next to the container; `beanie.testing.reset()` calls the clear of all of them. A state that is kept per class also gives `forget(classes)`, which `InitResult.close()` calls for the classes of its result. A test (`tests/ci/test_module_state_is_registered.py`) fails on a container that is neither registered nor listed there with the reason.
- Do not add a dependency for a small job. Optional parts have their own extra in `pyproject.toml`.

## Edit the documentation

Everything under `docs/` is written by hand, except the API reference. The reference comes from docstrings through `mkdocstrings`, and [Zensical](https://zensical.org) builds the site. Install the tools and build:

```shell
pip install -e ".[doc]"
python scripts/build_docs.py
```

The site is written to `site`. Open `site/index.html` or serve the folder with any static file server. The build reports broken links and anchors, fix them before you open a pull request. `zensical.toml` holds the menu.

Rules for the text of the documentation:

- Use simple words and short sentences.
- Explain a term before you use it.
- Show a complete example for each case, and run the example before you publish it.
- Use only the characters of a normal keyboard. No long dashes, arrows or pictures made of text.
- Name the limits and the errors plainly. Do not use advertising words.

## Pull requests

- Keep a pull request to one topic.
- Run the tests and `pre-commit run --all-files` first.
- CI runs the tests on every supported Python, MongoDB and Pydantic version. It must pass.
- The maintainer reviews and merges. Releases are made by the maintainer only, see [Publishing](publishing.md).
