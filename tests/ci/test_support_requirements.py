"""require_replica_set and require_server_version skip with a reason, and
fail when the CI variable demands the server. Each case runs in a real pytest
child process against the real test server."""

import os
from pathlib import Path

import pytest

from tests.support.database import server_dsn
from tests.support.process import run_pytest
from tests.support.servers import closed_url

pytestmark = pytest.mark.unit

INI = "[pytest]\nasyncio_mode = auto\nasyncio_default_fixture_loop_scope = session\nasyncio_default_test_loop_scope = session\n"

NEEDS_NEWER_SERVER = """
from pymongo import AsyncMongoClient
from tests.support.database import require_server_version, server_dsn


async def test_needs_a_server_from_the_future():
    async with AsyncMongoClient(server_dsn()) as client:
        await require_server_version(client, (99, 0))
"""

NEEDS_OLD_SERVER = """
from pymongo import AsyncMongoClient
from tests.support.database import require_server_version, server_dsn


async def test_needs_a_server_that_exists():
    async with AsyncMongoClient(server_dsn()) as client:
        await require_server_version(client, (3, 0))
"""

NEEDS_THE_VERSION_OF_THE_SERVER = """
from pymongo import AsyncMongoClient
from tests.support.database import (
    require_server_version,
    server_dsn,
    server_version,
)


async def test_needs_exactly_the_server_version():
    async with AsyncMongoClient(server_dsn()) as client:
        # the whole version, so that the minimum EQUALS the server version
        await require_server_version(client, await server_version(client))
"""

NEEDS_REPLICA_SET = """
from pymongo import AsyncMongoClient
from tests.support.database import require_replica_set, server_dsn


async def test_needs_a_replica_set():
    async with AsyncMongoClient(server_dsn()) as client:
        await require_replica_set(client)
"""


def child(tmp_path: Path, source: str, **extra: str) -> str:
    (tmp_path / "pytest.ini").write_text(INI, encoding="utf-8")
    (tmp_path / "test_child.py").write_text(source, encoding="utf-8")
    env = {**os.environ, "MONGODB_DSN": server_dsn(), **extra}
    done = run_pytest(
        "-rs",
        "-p",
        "no:cacheprovider",
        str(tmp_path / "test_child.py"),
        env=env,
    )
    return done.stdout


def test_an_older_server_skips_the_test_with_the_versions_in_the_reason(
    tmp_path,
):
    out = child(tmp_path, NEEDS_NEWER_SERVER)
    assert "1 skipped" in out
    assert "MongoDB 99.0 or newer" in out


def test_an_older_server_fails_the_test_when_the_ci_variable_is_set(tmp_path):
    out = child(tmp_path, NEEDS_NEWER_SERVER, BEANIE_REQUIRE_MONGO_99="1")
    assert "1 failed" in out
    assert "BEANIE_REQUIRE_MONGO_99" in out


def test_a_new_enough_server_runs_the_test(tmp_path):
    assert "1 passed" in child(tmp_path, NEEDS_OLD_SERVER)


def test_a_server_of_exactly_the_required_version_runs_the_test(tmp_path):
    # the minimum equals the version of the server: `>=`, not `>`
    out = child(tmp_path, NEEDS_THE_VERSION_OF_THE_SERVER)
    assert "1 passed" in out
    assert "skipped" not in out


def test_a_replica_set_runs_the_test(tmp_path):
    assert "1 passed" in child(
        tmp_path, NEEDS_REPLICA_SET, BEANIE_REQUIRE_REPLICA_SET="1"
    )


NEEDS_A_SERVER = """
import pytest

from tests.support.cache_servers import ServerKind, open_server


@pytest.mark.parametrize("kind", list(ServerKind))
async def test_needs_a_cache_server(kind):
    async with open_server(kind):
        pass
"""

UNMET = """
from tests.support.requirements import unmet


def test_a_need_that_is_not_met():
    unmet("BEANIE_REQUIRE_SOMETHING", "the skip reason", "the fail reason")
"""

CACHE_VARIABLES = (
    "REDIS_URL",
    "VALKEY_URL",
    "MEMCACHED_HOST",
    "MEMCACHED_PORT",
    "BEANIE_REQUIRE_CACHE_BACKENDS",
)


def cache_child(tmp_path: Path, **extra: str) -> str:
    (tmp_path / "pytest.ini").write_text(INI, encoding="utf-8")
    (tmp_path / "test_child.py").write_text(NEEDS_A_SERVER, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in CACHE_VARIABLES}
    env.update(extra)
    return run_pytest(
        "-rs",
        "-p",
        "no:cacheprovider",
        str(tmp_path / "test_child.py"),
        env=env,
    ).stdout


def test_a_need_that_is_not_met_skips_with_the_reason(tmp_path):
    (tmp_path / "pytest.ini").write_text(INI, encoding="utf-8")
    (tmp_path / "test_child.py").write_text(UNMET, encoding="utf-8")
    out = run_pytest(
        "-rs",
        "-p",
        "no:cacheprovider",
        str(tmp_path / "test_child.py"),
        env={
            k: v
            for k, v in os.environ.items()
            if k != "BEANIE_REQUIRE_SOMETHING"
        },
    ).stdout
    assert "1 skipped" in out
    assert "the skip reason" in out


def test_a_need_that_is_not_met_fails_when_its_variable_is_set(tmp_path):
    (tmp_path / "pytest.ini").write_text(INI, encoding="utf-8")
    (tmp_path / "test_child.py").write_text(UNMET, encoding="utf-8")
    out = run_pytest(
        "-rs",
        "-p",
        "no:cacheprovider",
        str(tmp_path / "test_child.py"),
        env={**os.environ, "BEANIE_REQUIRE_SOMETHING": "1"},
    ).stdout
    assert "1 failed" in out
    assert "BEANIE_REQUIRE_SOMETHING is set but the fail reason" in out


def test_cache_servers_that_are_not_set_skip_the_test(tmp_path):
    out = cache_child(tmp_path)
    assert "3 skipped" in out
    assert "REDIS_URL is not set" in out
    assert "MEMCACHED_HOST or MEMCACHED_PORT is not set" in out


def test_cache_servers_that_are_not_set_fail_the_test_in_ci(tmp_path):
    out = cache_child(tmp_path, BEANIE_REQUIRE_CACHE_BACKENDS="1")
    assert "3 failed" in out
    assert "BEANIE_REQUIRE_CACHE_BACKENDS is set but" in out


def test_cache_servers_that_do_not_answer_skip_the_test(tmp_path):
    out = cache_child(
        tmp_path,
        REDIS_URL=closed_url("redis"),
        VALKEY_URL=closed_url("redis"),
        MEMCACHED_HOST="127.0.0.1",
        MEMCACHED_PORT=closed_url().rsplit(":", 1)[1],
    )
    assert "3 skipped" in out
    assert "not reachable" in out
