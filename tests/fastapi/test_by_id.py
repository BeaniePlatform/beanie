"""Feature tests for `by_id` dependency in FastAPI routes."""

from typing import Annotated

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import Depends, FastAPI

from beanie import Document
from beanie.fastapi import beanie_lifespan, by_id
from tests.support.database import unique_database_name

pytestmark = pytest.mark.feature


class Article(Document):
    title: str
    price: float


class SkuItem(Document):
    id: int
    name: str


class SoftArticle(Document):
    title: str

    class Settings:
        use_soft_delete = True


def make_app(lifespan) -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.get("/articles/{id}")
    async def read_article(
        article: Annotated[Article, Depends(by_id(Article))],
    ) -> Article:
        return article

    @app.get("/shelf/{article_id}")
    async def read_named(
        article: Annotated[
            Article, Depends(by_id(Article, param="article_id"))
        ],
    ) -> str:
        return article.title

    @app.get("/skus/{id}")
    async def read_sku(
        sku: Annotated[SkuItem, Depends(by_id(SkuItem))],
    ) -> SkuItem:
        return sku

    @app.get("/soft/{id}")
    async def read_soft(
        article: Annotated[SoftArticle, Depends(by_id(SoftArticle))],
    ) -> SoftArticle:
        return article

    return app


@pytest.fixture
async def client(dsn, cli):
    name = unique_database_name("fastapi_id")
    app = make_app(
        beanie_lifespan(
            connection_string=dsn,
            database=name,
            document_models=[Article, SkuItem, SoftArticle],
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


async def test_by_id_returns_existing_document(client):
    article = await Article(title="tea", price=3.5).insert()
    response = await client.get(f"/articles/{article.id}")
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "tea"
    assert body["price"] == 3.5


async def test_by_id_returns_404_for_missing_document(client):
    response = await client.get("/articles/000000000000000000000000")
    assert response.status_code == 404
    assert response.json() == {"detail": "Article not found"}


async def test_by_id_returns_422_for_malformed_object_id(client):
    response = await client.get("/articles/not-an-id")
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["path", "id"]


async def test_by_id_supports_custom_path_parameter_name(client):
    article = await Article(title="coffee", price=5.0).insert()
    response = await client.get(f"/shelf/{article.id}")
    assert response.status_code == 200
    assert response.json() == "coffee"


async def test_by_id_describes_path_parameter_in_openapi_schema(client):
    schema = (await client.get("/openapi.json")).json()
    parameter = schema["paths"]["/articles/{id}"]["get"]["parameters"][0]
    assert parameter["name"] == "id"
    assert parameter["in"] == "path"


async def test_by_id_with_int_id_loads_document_and_validates_type(client):
    await SkuItem(id=42, name="kettle").insert()
    found = await client.get("/skus/42")
    assert found.status_code == 200
    assert found.json()["name"] == "kettle"

    missing = await client.get("/skus/999")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "SkuItem not found"}

    bad = await client.get("/skus/not-a-number")
    assert bad.status_code == 422
    assert bad.json()["detail"][0]["loc"] == ["path", "id"]


async def test_by_id_returns_404_for_soft_deleted_document(client):
    article = await SoftArticle(title="archived").insert()
    assert (await client.get(f"/soft/{article.id}")).status_code == 200
    await article.delete()
    deleted = await client.get(f"/soft/{article.id}")
    assert deleted.status_code == 404
    assert deleted.json() == {"detail": "SoftArticle not found"}
