"""Feature tests for `pagination` dependency in FastAPI routes."""

from typing import Annotated

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse

from beanie import Document
from beanie.exceptions import AnchorNotFoundError, CursorError
from beanie.fastapi import Pagination, beanie_lifespan, pagination
from beanie.queries import Page
from tests.support.database import unique_database_name

pytestmark = pytest.mark.feature


class ListingItem(Document):
    name: str
    price: float


def make_app(lifespan, *, with_paging_error_handlers: bool = False) -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    if with_paging_error_handlers:

        @app.exception_handler(CursorError)
        def bad_cursor(request, error):
            return JSONResponse({"detail": str(error)}, status_code=422)

        @app.exception_handler(AnchorNotFoundError)
        def no_anchor(request, error):
            return JSONResponse({"detail": str(error)}, status_code=404)

    @app.get("/items", response_model=Page[ListingItem])
    async def listing(
        page: Annotated[Pagination, Depends(pagination(max_limit=5))],
    ):
        return (
            await ListingItem.find()
            .sort("price")
            .paginate(**page.model_dump())
        )

    @app.get(
        "/items/plain",
        response_model=Page[ListingItem],
        response_model_by_alias=False,
    )
    async def plain(
        page: Annotated[Pagination, Depends(pagination())],
    ):
        return (
            await ListingItem.find()
            .sort("price")
            .paginate(**page.model_dump())
        )

    @app.get("/items/custom-default", response_model=Page[ListingItem])
    async def custom_default(
        page: Annotated[
            Pagination, Depends(pagination(max_limit=30, default_limit=7))
        ],
    ):
        return (
            await ListingItem.find()
            .sort("price")
            .paginate(**page.model_dump())
        )

    return app


@pytest.fixture
async def client(dsn, cli):
    name = unique_database_name("fastapi_pg")
    app = make_app(
        beanie_lifespan(
            connection_string=dsn,
            database=name,
            document_models=[ListingItem],
        )
    )
    try:
        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            yield http
    finally:
        await cli.drop_database(name)


async def seed_items(count: int = 12) -> None:
    await ListingItem.insert_many(
        [
            ListingItem(name=f"item-{number}", price=float(number))
            for number in range(count)
        ]
    )


async def test_pagination_caps_default_limit_at_max_limit(client):
    await seed_items()
    page = (await client.get("/items")).json()
    assert page["limit"] == 5
    assert len(page["items"]) == 5
    assert page["total"] == 12


async def test_pagination_honors_explicit_default_limit(client):
    await seed_items()
    page = (await client.get("/items/custom-default")).json()
    assert page["limit"] == 7
    assert len(page["items"]) == 7


async def test_skip_pagination_returns_slice_and_end_state(client):
    await seed_items()
    page = (await client.get("/items", params={"limit": 4, "skip": 8})).json()
    assert [item["name"] for item in page["items"]] == [
        "item-8",
        "item-9",
        "item-10",
        "item-11",
    ]
    assert page["has_more"] is False
    assert page["next"] is None


async def test_cursor_pagination_advances_pages_with_none_total(client):
    await seed_items()
    first = (await client.get("/items", params={"limit": 5})).json()
    second = (
        await client.get(
            "/items", params={"limit": 5, "cursor": first["next"]}
        )
    ).json()
    assert [item["name"] for item in second["items"]] == [
        "item-5",
        "item-6",
        "item-7",
        "item-8",
        "item-9",
    ]
    assert second["total"] is None


async def test_after_pagination_starts_after_anchor_id(client):
    await seed_items()
    first = (await client.get("/items", params={"limit": 5})).json()
    last_id = first["items"][-1]["_id"]
    second = (
        await client.get("/items", params={"limit": 5, "after": last_id})
    ).json()
    assert second["items"][0]["name"] == "item-5"


@pytest.mark.parametrize("limit", [6, 0, -1])
async def test_limit_out_of_bounds_returns_422(client, limit: int):
    response = await client.get("/items", params={"limit": limit})
    assert response.status_code == 422


async def test_negative_skip_returns_422(client):
    response = await client.get("/items", params={"skip": -1})
    assert response.status_code == 422


@pytest.mark.parametrize(
    "params",
    [
        {"skip": 1, "cursor": "abc"},
        {"skip": 1, "after": "000000000000000000000000"},
        {"cursor": "abc", "after": "000000000000000000000000"},
    ],
)
async def test_combining_paging_modes_returns_422(client, params: dict):
    response = await client.get("/items", params=params)
    assert response.status_code == 422
    assert "skip, cursor and after" in response.json()["detail"]


async def test_pagination_publishes_query_parameters_and_page_schema(client):
    schema = (await client.get("/openapi.json")).json()
    names = {
        param["name"]
        for param in schema["paths"]["/items"]["get"]["parameters"]
    }
    assert names == {"limit", "skip", "cursor", "after"}
    assert "Page_ListingItem_" in schema["components"]["schemas"]


async def test_response_model_by_alias_false_uses_id_field_name(client):
    await seed_items(2)
    page = (await client.get("/items/plain")).json()
    assert "id" in page["items"][0]
    assert "_id" not in page["items"][0]


async def test_bad_cursor_raises_cursor_error_when_unhandled(client):
    await seed_items(2)
    with pytest.raises(CursorError):
        await client.get("/items", params={"cursor": "not-a-valid-cursor"})


async def test_missing_after_anchor_raises_anchor_not_found_when_unhandled(
    client,
):
    await seed_items(2)
    with pytest.raises(AnchorNotFoundError):
        await client.get(
            "/items", params={"after": "000000000000000000000000"}
        )


async def test_cursor_and_anchor_errors_map_to_422_and_404_with_handlers(
    dsn, cli
):
    name = unique_database_name("fastapi_pg_err")
    app = make_app(
        beanie_lifespan(
            connection_string=dsn,
            database=name,
            document_models=[ListingItem],
        ),
        with_paging_error_handlers=True,
    )
    try:
        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            await seed_items(2)
            bad_cursor = await http.get(
                "/items", params={"cursor": "not-a-valid-cursor"}
            )
            assert bad_cursor.status_code == 422
            assert bad_cursor.json()["detail"]

            no_anchor = await http.get(
                "/items", params={"after": "000000000000000000000000"}
            )
            assert no_anchor.status_code == 404
            assert no_anchor.json()["detail"]
    finally:
        await cli.drop_database(name)
