"""Contract tests for OpenAPI schema generation with Beanie types and links."""

import json
from typing import Annotated

import pytest
from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, BeanieObjectId, Indexed, Link

pytestmark = pytest.mark.contract


class Shutter(Document):
    width: int
    height: int


class Lodge(Document):
    name: Annotated[str, Indexed()]
    height: Annotated[int, Indexed()] = 2
    shutters: list[Link[Shutter]]


class Villa(Document):
    name: str
    owner: Link["Steward"]


class Steward(Document):
    name: str
    villa: BackLink[Villa] = Field(
        json_schema_extra={"original_field": "owner"}
    )


Villa.model_rebuild()


def test_openapi_schema_with_object_id_indexed_link_and_backlink_is_json_serializable():
    app = FastAPI()

    @app.get("/shutters/{id}", response_model=Shutter)
    async def read_shutter(id: BeanieObjectId) -> Shutter:
        raise NotImplementedError

    @app.post("/lodges", response_model=Lodge)
    async def create_lodge(lodge: Lodge) -> Lodge:
        return lodge

    @app.post("/villas", response_model=Villa)
    async def create_villa(villa: Villa) -> Villa:
        return villa

    @app.get("/stewards/{id}", response_model=Steward)
    async def read_steward(id: BeanieObjectId) -> Steward:
        raise NotImplementedError

    schema = get_openapi(
        title="Beanie FastAPI OpenAPI Contract",
        version="1.0.0",
        routes=app.routes,
    )
    serialized = json.dumps(schema)

    assert isinstance(schema, dict)
    assert isinstance(serialized, str)
    assert len(serialized) > 0
    assert "/shutters/{id}" in schema["paths"]
    assert "/lodges" in schema["paths"]
    assert "/villas" in schema["paths"]
    assert "/stewards/{id}" in schema["paths"]
