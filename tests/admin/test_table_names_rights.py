"""Feature tests: the table view names documents only of collections the person may read."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from bson.dbref import DBRef
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.fields import Link, PydanticObjectId
from beanie.platform.access import AccessRole, Collections, Principal
from tests.support.admin import SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature

SECRET_NAME = "Hidden Holder"
OPEN_NAME = "Visible Holder"
LINKED_NAME = "Linked Holder"


class Holder(Document):
    name: str

    class Settings:
        name = "holders"


class Deposit(Document):
    title: str
    holder_id: PydanticObjectId | None = None
    keeper: Any = None
    owner: Link[Holder] | None = None

    class Settings:
        name = "deposits"


async def panel(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
    closed: str,
) -> SessionClient:
    await init_on(scratch_db, Holder, Deposit)
    shown = (
        await scratch_db["holders"].insert_one({"name": OPEN_NAME})
    ).inserted_id
    hidden = (
        await scratch_db["holders"].insert_one({"name": SECRET_NAME})
    ).inserted_id
    linked = (
        await scratch_db["holders"].insert_one({"name": LINKED_NAME})
    ).inserted_id
    await scratch_db["deposits"].insert_many(
        [
            {"title": "d1", "holder_id": shown},
            {"title": "d2", "holder_id": hidden},
            {"title": "d3", "keeper": DBRef("holders", hidden)},
            {"title": "d4", "owner": DBRef("holders", linked)},
        ]
    )
    return await make_embedded_client(
        models=[Holder, Deposit],
        person=Principal(
            name="ann",
            user_id="ann",
            roles=(
                AccessRole(
                    name="without-" + closed,
                    mode=Mode.READ_ONLY,
                    collections=Collections.ALL,
                    exclude=(Name(closed),),
                    rights=frozenset({Right.READ, Right.QUERY, Right.EXPORT}),
                ),
            ),
        ),
    )


TABLE = (
    "/c/deposits?view=table&cols=title&cols=holder_id&cols=keeper&cols=owner"
)


async def test_the_table_names_the_documents_of_a_collection_the_role_reads(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    client = await panel(scratch_db, make_embedded_client, "nothing")
    page = (await client.get(TABLE)).text
    assert OPEN_NAME in page
    assert SECRET_NAME in page
    assert LINKED_NAME in page


async def test_the_table_does_not_name_a_document_of_a_closed_collection(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    client = await panel(scratch_db, make_embedded_client, "holders")
    page = await client.get(TABLE)
    assert page.status_code == 200
    assert "d1" in page.text
    assert "d4" in page.text
    for name in (OPEN_NAME, SECRET_NAME, LINKED_NAME):
        assert name not in page.text


async def test_the_table_does_not_name_a_dbref_target_of_a_closed_collection(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    client = await panel(scratch_db, make_embedded_client, "holders")
    page = (
        await client.get("/c/deposits?view=table&cols=title&cols=keeper")
    ).text
    assert "d3" in page
    assert SECRET_NAME not in page


async def test_the_table_does_not_name_a_link_target_of_a_closed_collection(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    client = await panel(scratch_db, make_embedded_client, "holders")
    page = (
        await client.get("/c/deposits?view=table&cols=title&cols=owner")
    ).text
    assert "d4" in page
    assert LINKED_NAME not in page
