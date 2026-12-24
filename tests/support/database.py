"""The database of a test. The server address comes from MONGODB_DSN, the
name of a database is new for every call, so parallel runs never wipe each
other and no test names a fixed host, port or database.

`init(*models, **options)` is the way a test binds its models: it wraps
`beanie.testing.init_test_db` with the address and a unique name from here.

A test that needs a replica set calls `require_replica_set`: a server that is
not one skips the test with a reason; with BEANIE_REQUIRE_REPLICA_SET set (the
CI job that runs one) it fails instead. `require_server_version(client,
(8, 0))` does the same for a version, with BEANIE_REQUIRE_MONGO_<major>;
`require_atlas_search()` (before `init`) does the same for a server with Atlas Search
(mongodb/mongodb-atlas-local), with BEANIE_REQUIRE_ATLAS_SEARCH.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import pytest
from pymongo import AsyncMongoClient, monitoring
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import InvalidOperation, OperationFailure
from pymongo.uri_parser import parse_uri

from beanie import init_beanie
from beanie.testing import ThrowawayDatabase, init_test_db
from tests.support.requirements import unmet
from tests.support.search import eventually

DSN_VARIABLE = "MONGODB_DSN"
REQUIRE_REPLICA_SET_VARIABLE = "BEANIE_REQUIRE_REPLICA_SET"
REQUIRE_MONGO_VARIABLE = "BEANIE_REQUIRE_MONGO_{major}"
REQUIRE_ATLAS_SEARCH_VARIABLE = "BEANIE_REQUIRE_ATLAS_SEARCH"
DATABASE_NAME_LIMIT = 63


class DsnNotSetError(RuntimeError):
    """The environment variable with the address of the test server is empty."""

    def __init__(self) -> None:
        super().__init__(
            f"{DSN_VARIABLE} is not set. Hint: start a MongoDB for the tests "
            f"and export {DSN_VARIABLE}=<scheme>://<host>:<port>/ (add "
            "?directConnection=true for a replica set on a mapped port)."
        )


def server_dsn() -> str:
    """The address of the test server, from the environment only."""
    dsn = os.environ.get(DSN_VARIABLE)
    if not dsn:
        raise DsnNotSetError
    return dsn


def dsn_nodes(dsn: str) -> list[tuple[str, int]]:
    """Host and port pairs parsed by PyMongo from `dsn` (using PyMongo's
    default port when the URI omits one and handling multi-host URIs)."""
    return [
        (str(host), int(port)) for host, port in parse_uri(dsn)["nodelist"]
    ]


def dsn_with_database(name: str, **options: str) -> str:
    """The address of the test server with `name` as the database of the
    string (`mongodb://host:port/name?options`). The options of MONGODB_DSN
    stay and `options` (for example `appName="probe"`) are added to them. For
    the tests of `connection_string=`."""
    parts = urlsplit(server_dsn())
    query = [parts.query] if parts.query else []
    query.extend(f"{key}={value}" for key, value in options.items())
    return urlunsplit(parts._replace(path=f"/{name}", query="&".join(query)))


async def client_is_closed(client: AsyncMongoClient[Any]) -> bool:
    """True when the client refuses a command because it was closed."""
    try:
        await client.admin.command("ping")
    except InvalidOperation:
        return True
    return False


async def open_connections(
    client: AsyncMongoClient[Any], app_name: str
) -> int:
    """How many connections the server sees from clients that were made with
    `appName=<app_name>` in their connection string (idle ones included). A
    client that is closed leaves none. It needs the `$currentOp` privilege
    (`inprog` with `allUsers`): the test server of the suite has it, so a test
    that uses this helper has no skip."""
    cursor = await client.admin.aggregate(
        [
            {"$currentOp": {"allUsers": True, "idleConnections": True}},
            {"$match": {"appName": app_name}},
        ]
    )
    return len([entry async for entry in cursor])


async def wait_for_no_connections(
    client: AsyncMongoClient[Any], app_name: str
) -> None:
    """Fail unless the server sees no connection of the clients made with
    `appName=<app_name>` within the deadline (the server drops a closed
    connection a moment after the client closed it)."""
    await eventually(
        lambda: open_connections(client, app_name),
        lambda count: count == 0,
        f"a client made with appName={app_name} is still connected",
    )


def unique_database_name(prefix: str = "t") -> str:
    """A database name nobody else uses (the server allows 63 characters)."""
    name = f"beanie_{prefix}_{uuid4().hex[:12]}"
    if len(name) > DATABASE_NAME_LIMIT:
        raise ValueError(
            f"the prefix {prefix!r} makes a name of {len(name)} characters; "
            f"the server allows {DATABASE_NAME_LIMIT}. Hint: use a shorter prefix."
        )
    return name


@asynccontextmanager
async def scratch_database(
    prefix: str = "t",
    listeners: Iterable[monitoring.CommandListener] = (),
) -> AsyncIterator[AsyncDatabase[Any]]:
    """A new database on the test server, dropped when the block ends. The
    `listeners` (real driver listeners) see every command of its client."""
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), event_listeners=list(listeners)
    )
    name = unique_database_name(prefix)
    try:
        yield client[name]
    finally:
        await client.drop_database(name)
        await client.close()
        await asyncio.sleep(0)


def init(*models: type[Any], **options: Any) -> ThrowawayDatabase:
    """Bind `models` to a new database on the test server:

        async with init(Note, Author, skip_indexes=True) as database:
            ...

    `options` go to `init_beanie` unchanged. When the block ends the database
    is dropped, the client is closed and the process state is reset."""
    return init_test_db(models, dsn=server_dsn(), **options)


def init_with_client_options(
    *models: type[Any], client_options: Mapping[str, str], **options: Any
) -> ThrowawayDatabase:
    """`init` on a client made with more options of the connection string,
    for example `client_options={"tz_aware": "true"}`: the options are added to
    the address of `MONGODB_DSN`."""
    dsn = server_dsn()
    separator = "&" if "?" in dsn else "?"
    query = "&".join(f"{key}={value}" for key, value in client_options.items())
    return init_test_db(models, dsn=f"{dsn}{separator}{query}", **options)


async def init_on(
    database: AsyncDatabase[Any], *models: type[Any], **options: Any
) -> None:
    """Bind `models` to a database that already exists (a `scratch_database`
    or the `database` of an `init` result), as often as the test needs: a
    second call is the second `init_beanie` of a program. `options` go to
    `init_beanie` unchanged. The process state is reset by the root conftest
    after the test."""
    await init_beanie(
        database=database, document_models=list(models), **options
    )


def is_replica_set_reply(reply: Mapping[str, Any]) -> bool:
    """True when the answer of the `hello` command comes from a replica set."""
    return "setName" in reply


async def require_replica_set(client: AsyncMongoClient[Any]) -> None:
    """Skip the test on a server that is not a replica set (fail when CI
    demands one)."""
    if is_replica_set_reply(await client.admin.command("hello")):
        return
    unmet(
        REQUIRE_REPLICA_SET_VARIABLE,
        "the test server is not a replica set, the test needs one "
        f"(set {DSN_VARIABLE} to a replica set)",
        "the server is not a replica set (start mongod with --replSet and "
        "run rs.initiate)",
    )


async def has_atlas_search() -> bool:
    """Whether the test server answers the search index commands: Atlas, or
    mongodb-atlas-local. A plain mongod does not."""
    client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    probe = client[unique_database_name("probe")]["probe"]
    try:
        async for _ in await probe.list_search_indexes():
            pass
    except OperationFailure:
        return False
    finally:
        await client.close()
        await asyncio.sleep(0)
    return True


async def require_atlas_search() -> None:
    """Skip the test on a server without Atlas Search (a plain mongod; fail
    when CI demands one with BEANIE_REQUIRE_ATLAS_SEARCH). Call it BEFORE
    `init`: a model with search indexes cannot be set up on such a server.

    Atlas container: on a disk above about 85% full, mongot pauses its
    initial sync, so every search index stays PENDING and the Atlas rows time
    out. Start the container (image mongodb/mongodb-atlas-local:latest) with
    `--tmpfs /data/mongot:size=2g,mode=0777` so that mongot keeps its data in
    memory."""
    if await has_atlas_search():
        return
    unmet(
        REQUIRE_ATLAS_SEARCH_VARIABLE,
        "the test server has no Atlas Search (set "
        f"{DSN_VARIABLE} to mongodb/mongodb-atlas-local)",
        "the server has no Atlas Search (start mongodb/mongodb-atlas-local)",
    )


async def require_plain_server() -> None:
    """Skip the test on a server WITH Atlas Search: the test is about what a
    plain mongod answers to a search stage."""
    if await has_atlas_search():
        pytest.skip(
            "the test server has Atlas Search, the test needs a plain mongod"
        )


async def server_version(client: AsyncMongoClient[Any]) -> tuple[int, ...]:
    """The version of the test server, for example (8, 0, 3)."""
    info = await client.admin.command("buildInfo")
    return tuple(info["versionArray"][:3])


async def require_server_version(
    client: AsyncMongoClient[Any], minimum: tuple[int, int]
) -> None:
    """Skip the test on a server older than `minimum`. With
    BEANIE_REQUIRE_MONGO_<major> set (the CI job of that major version) an
    older server fails the test instead."""
    version = await server_version(client)
    if version >= minimum:
        return
    wanted = ".".join(str(part) for part in minimum)
    found = ".".join(str(part) for part in version)
    unmet(
        REQUIRE_MONGO_VARIABLE.format(major=minimum[0]),
        f"the test needs MongoDB {wanted} or newer, the server is {found}",
        f"the server is {found}, the test needs MongoDB {wanted} or newer",
    )


async def require_server_below(
    client: AsyncMongoClient[Any], limit: tuple[int, int]
) -> None:
    """Skip the test on a server of `limit` or newer: the test is about what
    an older server answers."""
    version = await server_version(client)
    if version >= limit:
        pytest.skip(
            f"the test needs a server older than "
            f"{'.'.join(str(part) for part in limit)}, the server is "
            f"{'.'.join(str(part) for part in version)}"
        )
