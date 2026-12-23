"""Feature tests verifying that the analysis page obeys role collection rights."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, Principal
from tests.support.admin import SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature

SECRET = "closed-row"


class Shop(Document):
    tenant: str
    name: str

    class Settings:
        name = "an_shops"


class Staff(Document):
    shop_name: str
    nick: str

    class Settings:
        name = "an_staff"


class ClosedRecord(Document):
    tag: str

    class Settings:
        name = "an_closed"


@pytest.fixture
async def client(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> SessionClient:
    await init_on(scratch_db, Shop, Staff, ClosedRecord)
    await scratch_db["an_shops"].insert_many(
        [
            {"tenant": "a", "name": "open-shop"},
            {"tenant": "b", "name": "other-shop"},
        ]
    )
    await scratch_db["an_staff"].insert_many(
        [{"shop_name": "open-shop", "nick": "sa"}]
    )
    await scratch_db["an_closed"].insert_one({"tag": SECRET})
    return await make_embedded_client(
        models=[Shop, Staff, ClosedRecord],
        person=Principal(
            name="ann",
            user_id="ann",
            roles=(
                AccessRole(
                    name="without-closed",
                    mode=Mode.READ_ONLY,
                    collections=Collections.ALL,
                    exclude=(Name("an_closed"),),
                    rights={Right.READ, Right.QUERY, Right.EXPORT},
                ),
            ),
        ),
    )


def address(collection: str, *steps: str, **extra: str) -> str:
    params = [("s", step) for step in steps] + list(extra.items())
    return f"/c/{collection}/analysis?{urlencode(params)}"


async def test_a_group_counts_every_row_the_role_reaches(
    client: SessionClient,
) -> None:
    page = await client.get(address("an_shops", "group|tenant|n=count"))
    assert page.status_code == 200
    flat = page.text.replace(" ", "").replace("\n", "")
    assert ">a<" in flat
    assert ">b<" in flat


async def test_a_join_between_two_open_collections_works(
    client: SessionClient,
) -> None:
    page = await client.get(
        address("an_staff", "join|an_shops|shop_name|name|left")
    )
    assert page.status_code == 200
    assert "not a collection you can join" not in page.text
    assert 'role="alert"' not in page.text
    assert "sa" in page.text
    assert "open-shop" in page.text


async def test_a_join_into_a_collection_the_role_may_not_read_is_refused(
    client: SessionClient,
) -> None:
    page = await client.get(
        address("an_staff", "join|an_closed|shop_name|tag")
    )
    assert page.status_code == 200
    assert SECRET not in page.text
    assert "not a collection you can join" in page.text


async def test_the_page_of_a_collection_the_role_may_not_read_is_refused(
    client: SessionClient,
) -> None:
    page = await client.get("/c/an_closed/analysis")
    assert page.status_code == 404
    assert SECRET not in page.text
