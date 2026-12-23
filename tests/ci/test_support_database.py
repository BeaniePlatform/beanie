"""tests/support/database.py: the address comes from the environment, every
database is new, `init` binds the models of the test and cleans up after it."""

from urllib.parse import urlsplit, urlunsplit

import pytest
from pymongo import AsyncMongoClient

from beanie import Document
from beanie.exceptions import CollectionNotInitializedError
from tests.support.database import (
    DSN_VARIABLE,
    DsnNotSetError,
    dsn_nodes,
    init,
    init_with_client_options,
    is_replica_set_reply,
    require_replica_set,
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.unit


class Note(Document):
    title: str

    class Settings:
        indexes = ["title"]


def test_the_server_address_is_the_environment_variable(monkeypatch):
    monkeypatch.setenv(DSN_VARIABLE, "a-dsn-from-the-environment")
    assert server_dsn() == "a-dsn-from-the-environment"


def test_a_missing_server_address_is_an_error_that_names_the_variable(
    monkeypatch,
):
    monkeypatch.delenv(DSN_VARIABLE, raising=False)
    with pytest.raises(DsnNotSetError, match=DSN_VARIABLE):
        server_dsn()


def test_a_database_name_is_new_every_time_and_fits_the_server_limit():
    names = {unique_database_name("probe") for _ in range(50)}
    assert len(names) == 50
    assert all(name.startswith("beanie_probe_") for name in names)
    assert all(len(name) <= 63 for name in names)


async def test_a_scratch_database_is_dropped_when_the_block_ends():
    async with AsyncMongoClient(server_dsn()) as client:
        async with scratch_database("scratch") as database:
            await database["things"].insert_one({"kind": "probe"})
            name = database.name
            assert name in await client.list_database_names()
        assert name not in await client.list_database_names()


async def test_init_binds_the_models_to_a_new_database_and_drops_it():
    async with AsyncMongoClient(server_dsn()) as client:
        async with init(Note) as first:
            await Note(title="a").insert()
            assert await Note.find_one(Note.title == "a") is not None
            assert first.name in await client.list_database_names()
        assert first.name not in await client.list_database_names()
        async with init(Note) as second:
            assert await Note.find_one(Note.title == "a") is None
        assert second.name != first.name


async def test_init_leaves_the_models_not_set_up_when_the_block_ends():
    async with init(Note):
        await Note(title="a").insert()
    with pytest.raises(CollectionNotInitializedError):
        await Note.find_one()


async def test_init_gives_the_options_to_init_beanie():
    async with init(Note, skip_indexes=True):
        await Note(title="a").insert()
        indexes = await Note.get_pymongo_collection().index_information()
    assert list(indexes) == ["_id_"]
    async with init(Note):
        indexes = await Note.get_pymongo_collection().index_information()
    assert sorted(indexes) == ["_id_", "title_1"]


async def test_a_replica_set_reply_is_seen_on_a_replica_set_server():
    async with AsyncMongoClient(server_dsn()) as client:
        await require_replica_set(client)
        reply = await client.admin.command("hello")
    assert is_replica_set_reply(reply) is True


def test_a_reply_without_a_set_name_is_not_a_replica_set():
    assert (
        is_replica_set_reply({"ismaster": True, "maxWireVersion": 25}) is False
    )


async def test_the_fresh_fixture_binds_models_and_drops_the_databases(
    fresh, cli
):
    first = await fresh(Note)
    await Note(title="a").insert()
    second = await fresh(Note)
    assert first.name != second.name
    assert await Note.find().count() == 0
    assert first.name in await cli.list_database_names()


async def test_the_databases_of_the_fresh_fixture_are_gone_after_the_test(
    cli,
):
    names = await cli.list_database_names()
    assert not [name for name in names if name.startswith("fresh")]


async def test_init_with_client_options_makes_the_client_with_those_options():
    async with init_with_client_options(
        Note, client_options={"tz_aware": "true"}
    ) as thrown:
        assert thrown.client.options.codec_options.tz_aware is True
        await Note(title="x").insert()
        assert await Note.find_one(Note.title == "x") is not None


async def test_init_without_client_options_keeps_the_default_client():
    async with init(Note) as thrown:
        assert thrown.client.options.codec_options.tz_aware is False


def test_dsn_nodes_resolves_explicit_default_and_multiple_hosts():
    dsn = server_dsn()
    parts = urlsplit(dsn)
    assert parts.hostname is not None
    expected_port = parts.port or AsyncMongoClient.PORT
    assert dsn_nodes(dsn) == [(parts.hostname, expected_port)]

    without_port = urlunsplit(parts._replace(netloc=parts.hostname))
    assert dsn_nodes(without_port) == [(parts.hostname, AsyncMongoClient.PORT)]

    multi_host = urlunsplit(
        parts._replace(netloc=f"{parts.netloc},{parts.netloc}", query="")
    )
    assert dsn_nodes(multi_host) == [
        (parts.hostname, expected_port),
        (parts.hostname, expected_port),
    ]
