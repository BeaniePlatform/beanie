"""docs/odm/init.md "What init_beanie returns" and "Errors": a client that
`init_beanie` made from `connection_string` is closed when the call fails (an
error of a class, a cancelled hook, a failing extra database); a client the
caller gave stays open. A client Beanie made, or was given, names Beanie in
its driver metadata, and a server that cannot be reached is the driver's
`ServerSelectionTimeoutError`."""

import asyncio
from importlib.metadata import version

import pytest
from pymongo import IndexModel
from pymongo.errors import OperationFailure, ServerSelectionTimeoutError

from beanie import Document, init_beanie
from beanie.exceptions import InitError, ModelError
from tests.support.database import (
    client_is_closed,
    dsn_with_database,
    open_connections,
    scratch_database,
    unique_database_name,
    wait_for_no_connections,
)
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature


class Gadget(Document):
    title: str = ""


class OldStyleGadget(Document):
    class Collection:  # the removed way of naming a collection
        name = "old_style_gadgets"


class MisspeltGadget(Document):
    class Settings:
        no_such_setting = 1


class CancelledGadget(Document):
    @classmethod
    async def custom_init(cls):
        await asyncio.sleep(0)
        raise asyncio.CancelledError


class ConflictingGadget(Document):
    class Settings:
        name = "conflicting_gadgets"
        indexes = [IndexModel([("serial", 1)], name="the_name")]


@pytest.fixture
async def database():
    async with scratch_database("owned") as database:
        yield database


@pytest.mark.parametrize(
    "model, error",
    [
        (OldStyleGadget, ModelError),
        (MisspeltGadget, ModelError),
        (CancelledGadget, asyncio.CancelledError),
    ],
)
async def test_a_failed_call_closes_the_client_it_made(cli, model, error):
    name = unique_database_name("owned")
    app_name = unique_database_name("app")

    with pytest.raises(error):
        await init_beanie(
            connection_string=dsn_with_database(name, appName=app_name),
            document_models=[model],
        )

    await wait_for_no_connections(cli, app_name)


async def test_a_call_that_succeeds_leaves_the_client_it_made_connected(cli):
    name = unique_database_name("owned")
    app_name = unique_database_name("app")
    result = await init_beanie(
        connection_string=dsn_with_database(name, appName=app_name),
        document_models=[Gadget],
    )
    try:
        assert await open_connections(cli, app_name) > 0
    finally:
        await result.close()
        await cli.drop_database(name)

    await wait_for_no_connections(cli, app_name)


@pytest.mark.parametrize(
    "model, error",
    [
        (OldStyleGadget, ModelError),
        (MisspeltGadget, ModelError),
        (CancelledGadget, asyncio.CancelledError),
    ],
)
async def test_a_failed_call_leaves_a_client_that_was_given_open(
    database, model, error
):
    with pytest.raises(error):
        await init_beanie(database=database, document_models=[model])

    assert not await client_is_closed(database.client)
    assert (await database.command("ping"))["ok"] == 1


async def test_a_failed_extra_database_closes_every_client_it_made(cli):
    """The extra database cannot be prepared (it holds an index of the same
    name with other keys): the client made for the main connection string and
    the one made for the extra one are both closed."""
    main = unique_database_name("owned")
    extra = unique_database_name("owned_extra")
    main_app = unique_database_name("app")
    extra_app = unique_database_name("app")
    await cli[extra]["conflicting_gadgets"].create_index(
        [("other_key", 1)], name="the_name"
    )
    try:
        with pytest.raises(OperationFailure):
            await init_beanie(
                connection_string=dsn_with_database(main, appName=main_app),
                document_models=[ConflictingGadget],
                connection_strings=[
                    dsn_with_database(extra, appName=extra_app)
                ],
            )

        await wait_for_no_connections(cli, main_app)
        await wait_for_no_connections(cli, extra_app)
    finally:
        await cli.drop_database(main)
        await cli.drop_database(extra)


def driver_of(client) -> dict[str, str]:
    return client.options.pool_options.metadata["driver"]


async def test_the_client_made_by_beanie_names_beanie_and_its_version_in_the_driver_metadata():
    name = unique_database_name("owned")
    result = await init_beanie(
        connection_string=dsn_with_database(name), document_models=[Gadget]
    )
    try:
        driver = driver_of(result.client)
        assert "beanie" in driver["name"]
        assert version("beanie") in driver["version"]
    finally:
        await result.client.drop_database(name)
        await result.close()


async def test_a_given_client_gets_the_same_driver_metadata(database):
    await init_beanie(database=database, document_models=[Gadget])

    driver = driver_of(database.client)
    assert "beanie" in driver["name"]
    assert version("beanie") in driver["version"]


@pytest.mark.parametrize(
    "call",
    [
        {"document_models": ["no_such_module.Gadget"]},
        {"document_models": ["os.Nope"]},
        {"document_models": [Gadget, 5]},
        {},
        {"document_models": [Gadget], "on_view_change": "explode"},
    ],
    ids=[
        "a module that does not exist",
        "a class the module does not have",
        "an item that is no model",
        "no models",
        "a wrong view change",
    ],
)
async def test_a_call_refused_before_the_server_is_used_leaves_no_client_connected(
    cli, call
):
    app_name = unique_database_name("app")

    with pytest.raises(InitError):
        await init_beanie(
            connection_string=dsn_with_database(
                unique_database_name("owned"), appName=app_name
            ),
            **call,
        )

    await wait_for_no_connections(cli, app_name)


async def test_a_server_that_cannot_be_reached_is_a_server_selection_error():
    string = closed_dsn(unique_database_name("owned"))

    with pytest.raises(ServerSelectionTimeoutError):
        await init_beanie(connection_string=string, document_models=[Gadget])
