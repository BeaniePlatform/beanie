"""The root conftest: the address of the test server from the environment
(MONGODB_DSN), one unique database per run, the garbage collector checks
(tests/ci/test_gc_*), the folder layers and the reset of the process state.
Nothing else: a model, a database name or an address never lives here."""

import gc
from pathlib import Path

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from tests.support.database import server_dsn, unique_database_name
from tests.support.layers import apply_folder_markers
from tests.support.process_state import reset_state

TESTS = Path(__file__).parent

# `fresh`, the fixture form of `init`, is in tests/support/fixtures.py
pytest_plugins = ["tests.support.fixtures"]


@pytest.fixture(scope="session")
def dsn() -> str:
    """The address of the test server, from MONGODB_DSN."""
    return server_dsn()


@pytest.fixture(scope="session")
async def cli(dsn):
    """A session client for plain server commands.

    It is not the client that `init` creates: sessions and transactions on a
    model must use `database.client` of the `init` result.
    """
    async with AsyncMongoClient(dsn) as client:
        yield client


@pytest.fixture(scope="session")
async def db(cli, dsn):
    """The one database of this run: a new name, dropped when the run ends."""
    name = unique_database_name("run")
    yield cli[name]
    try:
        await cli.drop_database(name)
    except PyMongoError:
        async with AsyncMongoClient(dsn) as cleanup:
            await cleanup.drop_database(name)


def pytest_addoption(parser):
    parser.addoption(
        "--gc-mode",
        choices=("module", "test"),
        default="module",
        help="when the garbage collector checks for a client left open: "
        "'module' (default, fast) once after each test module, a leak is "
        "reported on the last test of the module; 'test' after every test, "
        "a leak is reported on the test that made it (CI uses it)",
    )


def pytest_collection_modifyitems(items):
    """Every test gets the layer and the heavy markers of its folder
    (tests/support/layers.py)."""
    apply_folder_markers(items, TESTS)


def pytest_collection_finish(session):
    """
    Everything that exists when the tests are collected (imported modules,
    models, classes) is moved out of the garbage collector's view (#732). A
    full `gc.collect()` then only looks at what a module made, which costs
    milliseconds; before it looked at the whole heap and cost half a second a
    test (see `_collect_garbage_after_module`).
    """
    gc.collect()
    gc.freeze()


@pytest.fixture(autouse=True, scope="module")
def _collect_garbage_after_module(request):
    """
    `--gc-mode=module` (the default): an unclosed AsyncMongoClient warns when
    it is garbage collected, and filterwarnings=error turns that into a
    failure of whichever test is running then. A full `gc.collect()` after the
    last test of a module makes the leak fail inside that module (BEANI-2001),
    and the whole heap is then frozen, so that the next module's pass only
    looks at what that module made. A pass after EVERY test was 78 percent of
    the run time of tests/odm (777 s against 123 s): the tests leave about 28
    objects each (classes and models), the heap grew, and the cost of a pass
    grew with it. In this mode a leak is reported on the last test of its
    module, not on the test that made it, and what a module leaks but keeps
    alive is frozen and not reported later. `--gc-mode=test` (what CI runs)
    reports it on the test that made it. This fixture is made first and
    closed last in a module, so the clients of the module's own fixtures are
    closed before the pass.
    """
    yield
    if request.config.getoption("--gc-mode") == "module":
        gc.collect()
        gc.freeze()


@pytest.fixture(autouse=True)
def _collect_garbage_after_test(request):
    """
    `--gc-mode=test` (what CI runs): a full `gc.collect()` right after every
    test makes the test that leaks an unclosed client fail itself,
    deterministically. See `_collect_garbage_after_module` for the fast mode.
    """
    yield
    if request.config.getoption("--gc-mode") == "test":
        gc.collect()


@pytest.fixture(autouse=True)
def _single_database_process():
    """
    Back to the state of a fresh process after each test: no block is active
    and no database list is kept.
    """
    yield
    reset_state()
