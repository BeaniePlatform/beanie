"""Feature tests: the query page answers 400 when the query cannot run, and shows why (BEANI-1458)."""

from __future__ import annotations

import json
from collections.abc import Callable
from html import unescape
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, open_admin_client
from tests.support.database import init_on
from tests.support.servers import closed_dsn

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


@pytest.fixture
async def client(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> Any:
    await scratch_db["orders"].insert_many([{"n": i} for i in range(3)])
    return await make_client()


def _query(pipeline: list[dict[str, Any]]) -> str:
    return json.dumps({"collection": "orders", "pipeline": pipeline})


async def test_an_unknown_stage_is_400_and_the_page_says_so(
    client: Any,
) -> None:
    # the control: a query that runs is 200
    ran = await client.get(
        "/c/orders/query", params={"q": _query([{"$match": {"n": 1}}])}
    )
    assert ran.status_code == 200
    page = await client.get(
        "/c/orders/query", params={"q": _query([{"$nope": {}}])}
    )
    assert page.status_code == 400
    assert (
        "the stage '$nope' is unknown or not allowed. Use one of the "
        "documented aggregation stages."
    ) in unescape(page.text)


async def test_text_that_is_not_json_is_400_and_the_page_keeps_the_text(
    client: Any,
) -> None:
    page = await client.get("/c/orders/query", params={"q": "{not json"})
    assert page.status_code == 400
    assert (
        "The query is not valid JSON: Expecting property name enclosed in "
        "double quotes"
    ) in unescape(page.text)
    assert "{not json" in unescape(page.text)


async def test_saving_a_query_says_when_the_database_cannot_be_reached() -> (
    None
):
    async with open_admin_client(
        config=AdminConfig(key=KEY, connect_timeout_ms=200),
        uri=closed_dsn("unreachable_save", timeout_ms=200),
    ) as client:
        reply = await client.post(
            "/query/save",
            data={"q": "[]", "name": "x"},
            headers={"X-CSRF-Token": csrf_token(KEY)},
        )
    assert reply.status_code == 503
    assert "The database cannot be reached" in reply.text
