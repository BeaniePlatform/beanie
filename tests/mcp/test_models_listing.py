"""The topic `models` of `describe` lists every model the caller may use,
also one whose collection does not exist yet; the page of the database does
not repeat the list but points to the topic."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.feature

NOT_CREATED = "collection: not created yet"


class Made(Document):
    label: str = ""

    class Settings:
        name = "ml_made"


class Unborn(Document):
    label: str = ""

    class Settings:
        name = "ml_unborn"


class Forbidden(Document):
    label: str = ""

    class Settings:
        name = "ml_forbidden"


@pytest.fixture
async def shelf() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_models_listing") as db:
        await init_on(db, Made, Unborn, Forbidden)
        await Made(label="m").insert()
        yield db


async def test_models_lists_a_model_whose_collection_is_not_created_yet(
    shelf: AsyncDatabase[Any],
) -> None:
    assert "ml_unborn" not in await shelf.list_collection_names()
    box = LocalAssistant(
        shelf,
        "ml_made:view,query",
        "ml_unborn:view,query",
        models=[Made, Unborn],
    )

    page = await box.call("describe", {"topic": "models"})

    by_name = {row["model"]: row for row in page["models"]}
    assert set(by_name) == {"Made", "Unborn"}
    assert by_name["Unborn"]["collection"] == "ml_unborn"
    assert by_name["Unborn"]["state"] == NOT_CREATED
    assert "state" not in by_name["Made"]


async def test_models_never_names_a_model_the_caller_may_not_use(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(
        shelf,
        "ml_made:view,query",
        models=[Made, Unborn, Forbidden],
    )

    page = await box.call("describe", {"topic": "models"})

    assert [row["model"] for row in page["models"]] == ["Made"]
    assert "Forbidden" not in str(page)
    assert "Unborn" not in str(page)


async def test_the_database_page_points_to_the_topic_instead_of_listing(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shelf, "ml_made:view,query", models=[Made])

    page = await box.call("describe", {})

    assert "models" not in page
    assert "topic 'models'" in page["next"]
