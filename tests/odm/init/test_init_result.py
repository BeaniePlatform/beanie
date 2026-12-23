"""docs/odm/init.md "What init_beanie returns": the `InitResult` holds what
Beanie made, closes only the clients it made itself, and is an async context
manager."""

import pytest

from beanie import Document, InitResult, init_beanie
from beanie.database import Database
from tests.support.database import (
    client_is_closed,
    dsn_with_database,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Gadget(Document):
    title: str = ""


class Shelf(Document):
    title: str = ""

    class Settings:
        name = "result_shelves"


@pytest.fixture
async def database():
    async with scratch_database("result") as database:
        yield database


async def test_a_given_database_is_returned_and_its_client_stays_the_callers(
    database,
):
    result = await init_beanie(database=database, document_models=[Gadget])

    assert isinstance(result, InitResult)
    assert result.database is database
    assert result.client is database.client
    assert result.databases == [database]
    assert result.document_models == [Gadget]
    assert result.server_info.database_major_version > 0
    assert result.server_info.existing_collections == []

    await result.close()
    assert not await client_is_closed(database.client)


async def test_the_server_info_names_the_collections_that_existed_before_the_call(
    database,
):
    await database.create_collection("result_shelves")

    result = await init_beanie(database=database, document_models=[Shelf])

    assert result.server_info.existing_collections == ["result_shelves"]


async def test_a_connection_string_client_is_owned_and_closed_twice_without_error(
    cli,
):
    name = unique_database_name("result")
    result = await init_beanie(
        connection_string=dsn_with_database(name), document_models=[Gadget]
    )
    try:
        await Gadget(title="lamp").insert()
        assert result.client is result.database.client
        assert result.databases == [result.database]
    finally:
        await cli.drop_database(name)

    await result.close()
    assert await client_is_closed(result.client)
    await result.close()


async def test_the_result_is_an_async_context_manager_that_closes_the_clients_it_made(
    cli,
):
    name = unique_database_name("result")
    try:
        async with await init_beanie(
            connection_string=dsn_with_database(name),
            document_models=[Gadget],
        ) as result:
            client = result.client
            assert not await client_is_closed(client)
    finally:
        await cli.drop_database(name)

    assert await client_is_closed(client)


async def test_connection_strings_make_more_databases_that_are_prepared(cli):
    main, first, second = (unique_database_name("result") for _ in range(3))
    result = await init_beanie(
        connection_string=dsn_with_database(main),
        connection_strings=[
            dsn_with_database(first),
            dsn_with_database(second),
        ],
        document_models=[Gadget],
    )
    try:
        assert [database.name for database in result.databases] == [
            main,
            first,
            second,
        ]
        assert result.databases[0] is result.database
        async with Database(result.databases[1]):
            await Gadget(title="in the first").insert()
        async with Database(result.databases[2]):
            assert await Gadget.find_all().to_list() == []
        assert await Gadget.find_all().to_list() == []
    finally:
        await result.close()
        for name in (main, first, second):
            await cli.drop_database(name)

    for database in result.databases:
        assert await client_is_closed(database.client)


async def test_databases_and_connection_strings_can_be_mixed(cli, database):
    other = cli[unique_database_name("result")]
    made = unique_database_name("result")
    result = await init_beanie(
        database=database,
        databases=[other],
        connection_strings=[dsn_with_database(made)],
        document_models=[Gadget],
    )
    try:
        assert [item.name for item in result.databases] == [
            database.name,
            other.name,
            made,
        ]
        owned = result.databases[2].client
    finally:
        await result.close()
        await cli.drop_database(other.name)
        await cli.drop_database(made)

    assert await client_is_closed(owned)
    assert not await client_is_closed(database.client)
    assert not await client_is_closed(other.client)
