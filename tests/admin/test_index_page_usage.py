"""The index page shows how often each index was used, by an internal call of the service."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.admin import AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (OrdersRow,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def test_the_index_page_shows_how_often_an_index_was_used(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["orders"].insert_many([{"n": i} for i in range(5)])
    await scratch_db["orders"].create_index("n", name="by_n")
    await scratch_db["orders"].find_one({"n": 3})
    client: AdminClient = await make_client()
    page = await client.get("/c/orders/indexes")
    assert page.status_code == 200
    assert "by_n" in page.text
    assert "not available to this database user" not in page.text
    assert "not known" not in page.text
