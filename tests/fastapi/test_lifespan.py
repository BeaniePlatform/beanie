"""Feature tests for `beanie_lifespan` lifecycle management in FastAPI."""

from contextlib import asynccontextmanager

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from pymongo.errors import InvalidURI

from beanie import Document
from beanie.exceptions import FastAPISetupError, InitError, StateError
from beanie.fastapi import beanie_lifespan
from tests.support.database import client_is_closed, unique_database_name

pytestmark = pytest.mark.feature


class CatalogItem(Document):
    name: str
    price: float


def make_app(lifespan) -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.post("/items", status_code=201)
    async def create(name: str, price: float) -> dict[str, str]:
        item = await CatalogItem(name=name, price=price).insert()
        return {"id": str(item.id)}

    return app


async def test_lifespan_with_connection_string_initializes_beanie(dsn, cli):
    name = unique_database_name("fastapi_ls")
    app = make_app(
        beanie_lifespan(
            connection_string=dsn,
            database=name,
            document_models=[CatalogItem],
        )
    )
    try:
        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            response = await http.post(
                "/items", params={"name": "tea", "price": 3}
            )
            assert response.status_code == 201
            assert response.json()["id"]
    finally:
        await cli.drop_database(name)


async def test_lifespan_with_database_object_leaves_caller_client_open(cli):
    name = unique_database_name("fastapi_ls")
    app = make_app(
        beanie_lifespan(database=cli[name], document_models=[CatalogItem])
    )
    try:
        async with LifespanManager(app):
            await CatalogItem(name="mug", price=12).insert()
        assert not await client_is_closed(cli)
        collection = cli[name][CatalogItem.beanie_model.collection_name]
        assert await collection.count_documents({}) == 1
    finally:
        await cli.drop_database(name)


async def test_lifespan_with_connection_string_closes_owned_client(dsn, cli):
    name = unique_database_name("fastapi_ls")
    lifespan = beanie_lifespan(
        connection_string=dsn,
        database=name,
        document_models=[CatalogItem],
    )
    try:
        async with lifespan:
            owned_client = lifespan.client
            assert owned_client is not None
            assert not await client_is_closed(owned_client)
        assert await client_is_closed(owned_client)
    finally:
        await cli.drop_database(name)


async def test_lifespan_composes_inside_user_lifespan(dsn, cli):
    name = unique_database_name("fastapi_ls")
    counts: list[int] = []

    @asynccontextmanager
    async def outer_lifespan(app: FastAPI):
        async with beanie_lifespan(
            connection_string=dsn,
            database=name,
            document_models=[CatalogItem],
        ):
            counts.append(await CatalogItem.find().count())
            yield

    try:
        async with LifespanManager(FastAPI(lifespan=outer_lifespan)):
            pass
        assert counts == [0]
    finally:
        await cli.drop_database(name)


def test_lifespan_rejects_connection_string_with_database_object(dsn, cli):
    name = unique_database_name("fastapi_ls")
    with pytest.raises(
        FastAPISetupError,
        match="not a connection_string with a database object",
    ) as caught:
        beanie_lifespan(
            connection_string=dsn,
            database=cli[name],
            document_models=[CatalogItem],
        )
    assert caught.value.beanie_hint


async def test_failing_start_closes_owned_client_and_preserves_cause(dsn, cli):
    name = unique_database_name("fastapi_ls")
    lifespan = beanie_lifespan(
        connection_string=dsn,
        database=name,
        document_models=["no_such_module_for_beanie.Missing"],
    )
    try:
        with pytest.raises(InitError) as caught:
            async with lifespan:
                raise AssertionError("lifespan body must not run")
        assert isinstance(caught.value.__cause__, ImportError)
        assert lifespan.client is not None
        assert await client_is_closed(lifespan.client)
    finally:
        await cli.drop_database(name)


async def test_failing_start_keeps_caller_client_open(cli):
    name = unique_database_name("fastapi_ls")
    lifespan = beanie_lifespan(
        database=cli[name],
        document_models=["no_such_module_for_beanie.Missing"],
    )
    try:
        with pytest.raises(InitError) as caught:
            async with lifespan:
                raise AssertionError("lifespan body must not run")
        assert isinstance(caught.value.__cause__, ImportError)
        assert lifespan.client is None
        assert not await client_is_closed(cli)
    finally:
        await cli.drop_database(name)


async def test_reentering_running_lifespan_raises_state_error(dsn, cli):
    name = unique_database_name("fastapi_ls")
    lifespan = beanie_lifespan(
        connection_string=dsn,
        database=name,
        document_models=[CatalogItem],
    )
    try:
        async with lifespan:
            owned_client = lifespan.client
            assert owned_client is not None
            with pytest.raises(StateError) as caught:
                await lifespan.__aenter__()
            assert caught.value.beanie_hint
            assert lifespan.client is owned_client
            assert not await client_is_closed(owned_client)
        assert await client_is_closed(owned_client)
    finally:
        await cli.drop_database(name)


async def test_lifespan_can_be_reentered_after_clean_exit(dsn, cli):
    name = unique_database_name("fastapi_ls")
    lifespan = beanie_lifespan(
        connection_string=dsn,
        database=name,
        document_models=[CatalogItem],
    )
    try:
        for _ in range(2):
            async with lifespan:
                assert lifespan.client is not None
                assert not await client_is_closed(lifespan.client)
    finally:
        await cli.drop_database(name)


async def test_invalid_uri_does_not_leave_lifespan_locked():
    lifespan = beanie_lifespan(
        connection_string="notamongo://invalid",
        database="shop",
        document_models=[CatalogItem],
    )
    for _ in range(2):
        with pytest.raises(InvalidURI):
            await lifespan.__aenter__()
