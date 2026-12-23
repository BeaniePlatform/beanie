"""End-to-end scenario test through the public `beanie.fastapi` API.

Follows the user story from `docs/batteries/fastapi.md`: a FastAPI app using
`beanie_lifespan`, `by_id`, `pagination`, `add_beanie_error_handlers`, and
explicit handlers for `CursorError` and `AnchorNotFoundError`.
"""

from typing import Annotated

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse

from beanie import Document
from beanie.exceptions import (
    AnchorNotFoundError,
    CursorError,
    RevisionConflictError,
)
from beanie.fastapi import (
    Pagination,
    add_beanie_error_handlers,
    beanie_lifespan,
    by_id,
    pagination,
)
from beanie.queries import Page
from tests.support.database import unique_database_name

pytestmark = pytest.mark.scenario


class ShopProduct(Document):
    name: str
    price: float

    class Settings:
        use_revision = True


def build_shop_app(dsn: str, database_name: str) -> FastAPI:
    app = FastAPI(
        lifespan=beanie_lifespan(
            connection_string=dsn,
            database=database_name,
            document_models=[ShopProduct],
        )
    )
    add_beanie_error_handlers(app)

    @app.exception_handler(CursorError)
    def bad_cursor(request, error):
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(AnchorNotFoundError)
    def no_anchor(request, error):
        return JSONResponse({"detail": str(error)}, status_code=404)

    @app.post("/products", status_code=201)
    async def create(name: str, price: float) -> ShopProduct:
        return await ShopProduct(name=name, price=price).insert()

    @app.get("/products/{id}")
    async def read(
        product: Annotated[ShopProduct, Depends(by_id(ShopProduct))],
    ) -> ShopProduct:
        return product

    @app.get("/products", response_model=Page[ShopProduct])
    async def listing(
        page: Annotated[Pagination, Depends(pagination(max_limit=2))],
    ):
        return (
            await ShopProduct.find().sort("name").paginate(**page.model_dump())
        )

    @app.post("/products/{id}/conflict")
    async def trigger_conflict(
        product: Annotated[ShopProduct, Depends(by_id(ShopProduct))],
    ) -> ShopProduct:
        stale = await ShopProduct.get(product.id)
        assert stale is not None
        product.price += 1.0
        await product.save()
        stale.price += 2.0
        await stale.save()
        return stale

    @app.delete("/products/{id}", status_code=204)
    async def remove(
        product: Annotated[ShopProduct, Depends(by_id(ShopProduct))],
    ) -> None:
        await product.delete()

    return app


async def test_fastapi_shop_workflow_end_to_end(dsn, cli):
    name = unique_database_name("fastapi_scn")
    app = build_shop_app(dsn, name)
    try:
        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            created_ids: list[str] = []
            for item_name, price in [
                ("apple", 1.5),
                ("bread", 2.5),
                ("cheese", 4.0),
            ]:
                created = await http.post(
                    "/products", params={"name": item_name, "price": price}
                )
                assert created.status_code == 201
                created_ids.append(created.json()["_id"])

            fetched = await http.get(f"/products/{created_ids[0]}")
            assert fetched.status_code == 200
            assert fetched.json()["name"] == "apple"

            assert (
                await http.get("/products/000000000000000000000000")
            ).status_code == 404
            assert (await http.get("/products/not-an-id")).status_code == 422

            first_page = await http.get("/products")
            assert first_page.status_code == 200
            first_body = first_page.json()
            assert [p["name"] for p in first_body["items"]] == [
                "apple",
                "bread",
            ]
            assert first_body["total"] == 3
            assert first_body["has_more"] is True

            second_page = await http.get(
                "/products", params={"cursor": first_body["next"]}
            )
            assert second_page.status_code == 200
            assert [p["name"] for p in second_page.json()["items"]] == [
                "cheese"
            ]

            bad_cursor = await http.get(
                "/products", params={"cursor": "corrupted"}
            )
            assert bad_cursor.status_code == 422

            missing_anchor = await http.get(
                "/products", params={"after": "000000000000000000000000"}
            )
            assert missing_anchor.status_code == 404

            conflict = await http.post(f"/products/{created_ids[0]}/conflict")
            assert conflict.status_code == 409
            conflict_detail = conflict.json()["detail"]
            assert conflict_detail["code"] == RevisionConflictError.beanie_code
            assert conflict_detail["hint"]

            deleted = await http.delete(f"/products/{created_ids[0]}")
            assert deleted.status_code == 204
            after_delete = await http.get(f"/products/{created_ids[0]}")
            assert after_delete.status_code == 404
            assert after_delete.json() == {"detail": "ShopProduct not found"}
    finally:
        await cli.drop_database(name)
