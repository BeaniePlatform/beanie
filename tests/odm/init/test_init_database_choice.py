"""docs/odm/init.md "Choose the database": the database comes from `database=`
or from `connection_string=`, never from the environment, and exactly one of
the two is given. The shapes of the answer are in test_init_result.py."""

import pytest

from beanie import Document, init_beanie
from beanie.exceptions import InitError
from tests.support.database import (
    client_is_closed,
    dsn_with_database,
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Note(Document):
    title: str = ""


@pytest.fixture
async def database():
    async with scratch_database("choice") as database:
        yield database


async def test_a_given_database_is_the_one_the_models_use(database):
    result = await init_beanie(database=database, document_models=[Note])

    await Note(title="Milk").insert()

    assert result.database is database
    assert await Note.get_pymongo_collection().count_documents({}) == 1


async def test_the_data_by_position_and_the_flags_by_name_work(database):
    await init_beanie(database, [Note], skip_indexes=True)
    assert Note.get_pymongo_collection().database is database

    await init_beanie(
        database=database,
        document_models=[Note],
        allow_index_dropping=True,
        fast_start=True,
    )
    await Note(title="Milk").insert()
    assert await Note.get_pymongo_collection().count_documents({}) == 1


async def test_a_connection_string_makes_the_client_that_close_closes():
    name = unique_database_name("choice")
    result = await init_beanie(
        connection_string=dsn_with_database(name), document_models=[Note]
    )
    try:
        await Note(title="Milk").insert()
        assert result.database.name == name
        assert result.client is result.database.client
        assert await Note.get_pymongo_collection().count_documents({}) == 1
        assert not await client_is_closed(result.client)
    finally:
        await result.client.drop_database(name)
        await result.close()

    assert await client_is_closed(result.client)


async def test_neither_a_database_nor_a_connection_string_is_an_init_error_and_a_value_error():
    with pytest.raises(InitError) as caught:
        await init_beanie(document_models=[Note])

    assert isinstance(caught.value, ValueError)
    assert "not none and not both" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Pass database=... or connection_string=..., one of them."
    )


async def test_both_a_database_and_a_connection_string_are_refused(database):
    with pytest.raises(InitError, match="not none and not both"):
        await init_beanie(
            database=database,
            connection_string=dsn_with_database(database.name),
            document_models=[Note],
        )


async def test_a_connection_string_without_a_database_name_is_refused_with_a_hint():
    with pytest.raises(InitError) as caught:
        await init_beanie(
            connection_string=server_dsn(), document_models=[Note]
        )

    assert "the connection string needs a database name" in str(caught.value)
    assert "Put the database name after the host" in caught.value.beanie_hint
    assert "pass database=... instead" in caught.value.beanie_hint


async def test_an_extra_connection_string_without_a_database_name_is_refused(
    database,
):
    with pytest.raises(InitError) as caught:
        await init_beanie(
            database=database,
            connection_strings=[server_dsn()],
            document_models=[Note],
        )

    assert str(caught.value).startswith(
        "every connection string in connection_strings must contain "
        "the database name"
    )
    assert caught.value.beanie_hint.startswith(
        "Add the database name to the string"
    )
