"""FastAPI routes with Document request/response models, Links, and BackLinks."""

from typing import Annotated

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from pydantic import BaseModel, Field

from beanie import Document
from beanie.fastapi import beanie_lifespan
from beanie.fields import (
    BackLink,
    BeanieObjectId,
    Indexed,
    Link,
    WriteRules,
)
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Pane(Document):
    width: int
    height: int


class Cabin(Document):
    name: Annotated[str, Indexed()]
    height: Annotated[int, Indexed()] = 2
    panes: list[Link[Pane]]


class PaneReference(BaseModel):
    id: BeanieObjectId


class Cottage(Document):
    name: str
    owner: Link["Caretaker"]


class Caretaker(Document):
    name: str
    cottage: BackLink[Cottage] = Field(
        json_schema_extra={"original_field": "owner"}
    )


Cottage.model_rebuild()


async def test_post_document_body_and_response_model():
    async with scratch_database("fa_doc") as database:
        app = FastAPI(
            lifespan=beanie_lifespan(database=database, document_models=[Pane])
        )

        @app.post("/panes", response_model=Pane)
        async def create_pane(pane: Pane) -> Pane:
            await pane.create()
            return pane

        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            response = await http.post(
                "/panes", json={"width": 10, "height": 20}
            )

        assert response.status_code == 200
        body = response.json()
        assert body["width"] == 10
        assert body["height"] == 20
        assert isinstance(body["_id"], str)
        assert body["_id"] != ""


async def test_post_then_get_round_trip_returns_identical_json():
    async with scratch_database("fa_rt") as database:
        app = FastAPI(
            lifespan=beanie_lifespan(database=database, document_models=[Pane])
        )

        @app.post("/panes", response_model=Pane)
        async def create_pane(pane: Pane) -> Pane:
            await pane.create()
            return pane

        @app.get("/panes/{id}", response_model=Pane)
        async def get_pane(id: BeanieObjectId) -> Pane | None:
            return await Pane.get(id)

        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            created = await http.post(
                "/panes", json={"width": 10, "height": 20}
            )
            assert created.status_code == 200
            created_body = created.json()

            fetched = await http.get(f"/panes/{created_body['_id']}")

        assert fetched.status_code == 200
        assert fetched.json() == created_body


async def test_post_parent_with_inline_links_persists_children():
    async with scratch_database("fa_lnk") as database:
        app = FastAPI(
            lifespan=beanie_lifespan(
                database=database, document_models=[Pane, Cabin]
            )
        )

        @app.post("/cabins", response_model=Cabin)
        async def create_cabin(pane: Pane) -> Cabin:
            cabin = Cabin(name="pine", panes=[pane])
            await cabin.insert(link_rule=WriteRules.WRITE)
            return cabin

        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            response = await http.post(
                "/cabins", json={"width": 10, "height": 20}
            )
            assert response.status_code == 200
            body = response.json()
            assert len(body["panes"]) == 1

            stored_panes = await Pane.find_all().to_list()
            assert len(stored_panes) == 1
            assert stored_panes[0].width == 10
            assert stored_panes[0].height == 20


async def test_unfetched_link_from_id_serializes_in_dbref_json_shape():
    async with scratch_database("fa_ref") as database:
        app = FastAPI(
            lifespan=beanie_lifespan(
                database=database, document_models=[Pane, Cabin]
            )
        )

        @app.post("/cabins/from-id", response_model=Cabin)
        async def create_cabin_from_id(payload: PaneReference) -> Cabin:
            cabin = Cabin.model_validate(
                {"name": "pine", "panes": [Pane.link_from_id(payload.id)]}
            )
            await cabin.insert(link_rule=WriteRules.WRITE)
            return cabin

        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            pane = await Pane(width=10, height=20).insert()
            assert pane.id is not None

            response = await http.post(
                "/cabins/from-id", json={"id": str(pane.id)}
            )

        assert response.status_code == 200
        body = response.json()
        assert body["panes"] == [
            {"$ref": Pane.beanie_model.collection_name, "$id": str(pane.id)}
        ]


async def test_post_body_with_link_list_accepts_string_object_ids():
    async with scratch_database("fa_str") as database:
        app = FastAPI(
            lifespan=beanie_lifespan(
                database=database, document_models=[Pane, Cabin]
            )
        )

        @app.post("/cabins/by-ref", response_model=Cabin)
        async def create_cabin_by_ref(cabin: Cabin) -> Cabin:
            await cabin.insert(link_rule=WriteRules.WRITE)
            return cabin

        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            pane = await Pane(width=10, height=20).insert()
            assert pane.id is not None

            response = await http.post(
                "/cabins/by-ref",
                json={"name": "oak", "panes": [str(pane.id)]},
            )

        assert response.status_code == 200
        body = response.json()
        assert len(body["panes"]) == 1


async def test_plain_document_without_revision_omits_revision_id_in_json():
    async with scratch_database("fa_rev") as database:
        app = FastAPI(
            lifespan=beanie_lifespan(database=database, document_models=[Pane])
        )

        @app.post("/panes/save")
        async def save_pane(pane: Pane):
            return await pane.save()

        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            response = await http.post(
                "/panes/save", json={"width": 10, "height": 20}
            )

        assert response.status_code == 200
        body = response.json()
        assert "revision_id" not in body
        assert body == {"width": 10, "height": 20, "_id": body["_id"]}


async def test_document_with_reciprocal_link_and_backlink_saves_refreshes_and_serializes():
    async with scratch_database("fa_bl") as database:
        app = FastAPI(
            lifespan=beanie_lifespan(
                database=database, document_models=[Cottage, Caretaker]
            )
        )

        @app.post("/cottages", response_model=Cottage, status_code=201)
        async def create_cottage(cottage: Cottage) -> Cottage:
            cottage.owner = Caretaker(name="Cleo")
            await cottage.save(link_rule=WriteRules.WRITE)
            await cottage.refresh()
            return cottage

        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            response = await http.post(
                "/cottages",
                json={"name": "Willowbrook", "owner": {"name": "Whoever"}},
            )

        assert response.status_code == 201
        body = response.json()
        assert body["name"] == "Willowbrook"
        assert body["owner"]["name"] == "Cleo"
        assert (
            body["owner"]["cottage"]["collection"]
            == Cottage.beanie_model.collection_name
        )
