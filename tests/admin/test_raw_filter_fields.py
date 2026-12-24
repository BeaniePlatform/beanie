"""Feature tests for raw filters on text, nested, and password-named fields."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.admin import AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class UsersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "users"


MODELS: tuple[type[Document], ...] = (UsersRow,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


TOKEN = "TOKEN-ann-123"
SECRET = "swordfish-bob"


@pytest.fixture
async def client(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await scratch_db["users"].insert_many(
        [
            {
                "name": "ann",
                "password": "hunter2-ann",
                "profile": {"bio": "hi", "token": TOKEN},
            },
            {"name": "bob", "password": SECRET, "profile": {"bio": "yo"}},
        ]
    )
    await scratch_db["users"].create_index([("password", "text")])
    return await make_client()


async def raw_filter(
    client: AdminClient, spec: dict[str, Any]
) -> httpx2.Response:
    return await client.get("/c/users", params={"raw": json.dumps(spec)})


async def test_a_text_search_in_the_raw_filter_finds_the_row(
    client: AdminClient,
) -> None:
    page = await raw_filter(client, {"$text": {"$search": "swordfish"}})
    assert page.status_code == 200
    assert "bob" in page.text
    assert "ann" not in page.text.replace("annotation", "")


@pytest.mark.parametrize(
    "spec",
    [
        {"profile": {"bio": "hi", "token": TOKEN}},
        {"profile.token": TOKEN},
    ],
)
async def test_a_raw_filter_on_a_nested_field_finds_the_row(
    client: AdminClient, spec: dict[str, Any]
) -> None:
    page = await raw_filter(client, spec)
    assert page.status_code == 200
    assert "ann" in page.text
    assert "bob" not in page.text.replace("combobox", "")


async def test_the_table_shows_the_values_as_they_are(
    client: AdminClient,
) -> None:
    page = await client.get("/c/users")
    assert page.status_code == 200
    assert "ann" in page.text
    assert SECRET in page.text


async def test_the_delete_by_a_raw_filter_on_a_password_field_runs(
    client: AdminClient, scratch_db: AsyncDatabase[Any]
) -> None:
    page = await client.get(
        "/c/users/delete",
        params={"raw": json.dumps({"password": SECRET})},
    )
    assert page.status_code == 200
    assert "1 document" in page.text
    assert "bob" in page.text
    assert await scratch_db["users"].count_documents({}) == 2
