# tests/support

Helpers for the tests, never a model. `database.py` (address from
`MONGODB_DSN`, unique database names, `init(*models, **options)`,
`init_on(database, *models, **options)` for a second `init_beanie` on a
database that exists, `require_replica_set`, `require_server_version`, `require_atlas_search`
(skip on a plain mongod, fail with `BEANIE_REQUIRE_ATLAS_SEARCH`; run the
server with `docker run -p <port>:27017 mongodb/mongodb-atlas-local` and
`MONGODB_DSN=mongodb://localhost:<port>/?directConnection=true`),
`init_with_client_options` for a client made with more connection options such
as `tz_aware`), `requirements.py` (`unmet(variable, skip_reason,
fail_reason)`: the one place that skips a test whose need is not met, or fails
it when the CI variable of that need is set; every `require_*` helper uses
it), `cache_servers.py` (the real Redis, Valkey and Memcached of the
environment for the tests marked `cache_server`: `open_server(kind)` gives a
`Server` with `cache(...)` to make a backend, `keys_of`, `version_key` and
`delete`; `REDIS_URL`, `VALKEY_URL`, `MEMCACHED_HOST` and `MEMCACHED_PORT` name
the servers, `BEANIE_REQUIRE_CACHE_BACKENDS` makes a missing one fail), `indexes.py` (`index_state`, `index_names`, `IndexCommandLog`: the index
commands a real driver listener sees), `commands.py` (`AggregateLog`: the `aggregate` commands a real driver listener sees, with their time limit and session; `CommandLog`: the names and bodies of all the commands on a database, for "nothing was sent"), `process.py` (child
processes), `servers.py` (a small real HTTP server, a closed port, `closed_url(scheme)`),
`search.py` (`eventually`: read again until an Atlas Search index has caught up, with a deadline), `failpoint.py`, `process_state.py`, `layers.py` (folder default markers) and
`rules.py` (the guard engine, run by `tests/ci/test_new_tests_rules.py`).

## Where to start a run

The shared virtualenv is installed editable from the main checkout, so a run
can import the main checkout's `beanie` instead of the worktree's. Start
pytest (or `ptest`) in the ROOT of the worktree: `python -m pytest` puts that
folder first on `sys.path`. From any other folder set
`PYTHONPATH=<worktree>:<worktree>/notebook`.
`tests/ci/test_the_checkout_under_test_is_imported.py` fails when `beanie` or
`tests` comes from outside the rootdir.

## The session client and the init client

The session fixture `cli` is a different client from the one `init` creates.
Sessions and transactions on a model must use `database.client` of the
`init` result, not `cli`.

## The guard and what it does not see

`python -m tests.support.rules` (and `tests/ci/test_new_tests_rules.py`) reads
every file under tests/ with `ast`; there is no allow-list. It finds, among
others: a fixed port (`PORT = 8000`, `port=8000`, `--port 8000`), a fixed
host with a port variable (`f"http://<host>:{p}"`, `+`, `%`, `.format`), a
database named in the test, `sys.modules` written, an attribute set on an
imported class or module, a dunder set on a class, a repo root counted up
from `__file__` (use `REPOSITORY`), a skip for a missing file also through a
variable, a model changed under another name (alias chain, annotated,
tuple, loop variable, walrus), mock reached through `import unittest as ut`
or `import_module` under another name, an autouse fixture under another
name (`from pytest import fixture as fx`), and work package words in a folder
name (`wave0`, `wp1`, `stage2`, `cluster3`, `batch4`).

Also found since round 4: a repo root counted up through a variable that
holds `__file__` (`HERE = Path(__file__).parent; HERE.parent`, `.parents[n]`,
`.resolve()`, `os.path.join(..., "..")`, `Path / ".."`, `rsplit`), writes to
`os.environ` (`[...] =`, `update`, `pop`, `putenv`, also through
`from os import environ` or one alias; use `monkeypatch.setenv`), a literal
host and port in `bind`, `connect`, `create_connection`,
`open_connection`, `{"port": 8000}`, `obj.port = 8000`, `-p 8000`, and
`fixture(params=<listing>)`. A name with digits is a task number unless its
token is in `DOMAIN_TOKENS` (`hs256`, `sha256`, `md5`, `s3`, `v2`, `v3`,
`utf8`, `oauth2`, `http2`, `ipv6`, each with its reason in rules.py).

What stays open (stated limits, found only in review):

- a database named through a variable that is not called `mongo`,
  `mongo_client`, `mongodb_client`, `client` or `cli`
  (`db = AsyncMongoClient(...)[...]`, `c.mydb`).
- an alias of an alias for mock or for `fixture` through an assignment
  inside a function or a class, and an alias bound by a call result.
- a skip because a file is missing that is decided in another function or
  another file (`if not there(): pytest.skip()`).
- global state of the test process other than the ones above: `os.chdir`,
  `sys.path.insert`, `sys.argv`, `gc`, `signal`, `warnings` filters,
  `logging` configuration, a registry `.clear()`.
- `Note.get_settings().x = ...`, `create_model(...)` and `type(...)`
  factories: a class that is not written as a `class` statement is not a
  model for the guard.
- a mutation inside a helper that receives the class (`def patch(model):
  model.x = 1`), and an attribute set on a call result (`obj().x = 1`,
  `n.__class__.x = 1`, `type(Note(x=1)).x = 1`) or through `vars(...)`.
- a host or port built at run time from parts (`"loc" + "alhost"`, a port
  read from a file), a positional port in a command line without a flag.
- a marker added in a conftest hook (`pytest_collection_modifyitems`).
- an alias of a model bound through a function argument, an attribute
  (`self.model = Note`) or a call result, and `for a, b in [(Note, X)]`.
- a file list built by a helper whose name is not a listing call.
- a `sys.modules` change through `setattr(sys, ...)`, `importlib` internals
  or `vars(sys)["modules"]`.
- a repo root taken from a string (`"../.."`) or from a function argument,
  from a walrus (`(h := Path(__file__).parent).parent`), from a tuple unpack
  (`H, X = Path(__file__).parent, 1`) or from a path passed through a
  function of the test itself.
