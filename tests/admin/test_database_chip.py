"""The header of a panel page names the database in use."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

pytestmark = pytest.mark.feature


async def test_a_signed_in_page_names_the_database(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["orders"].insert_one({"n": 1})
    client = await make_client()
    page = await client.get("/")
    assert page.status_code == 200
    assert f'class="db-name">{scratch_db.name}<' in page.text
