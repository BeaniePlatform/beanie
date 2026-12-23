"""The panel asks for the view of a collection before it shows or changes
it, whatever else the role holds."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.platform.access import AccessRole, Collections, Principal
from tests.support.admin import SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Cup(Document):
    colour: str

    class Settings:
        name = "vnp_cups"


def _person(*rights: Right) -> Principal:
    return Principal(
        name="ann",
        user_id="ann",
        roles=(
            AccessRole(
                name="blind",
                mode=Mode.FULL,
                collections=Collections.ALL,
                rights=frozenset(rights),
            ),
        ),
    )


async def _client(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
    *rights: Right,
) -> SessionClient:
    await init_on(scratch_db, Cup, skip_indexes=True)
    await scratch_db["vnp_cups"].insert_one({"colour": "blue"})
    return await make_embedded_client(models=[Cup], person=_person(*rights))


@pytest.mark.parametrize(
    "rights",
    [
        (Right.QUERY,),
        (Right.EDIT,),
        (Right.DELETE,),
        (Right.QUERY, Right.EDIT),
    ],
)
async def test_a_role_without_the_view_sees_and_changes_nothing(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
    rights: tuple[Right, ...],
) -> None:
    client = await _client(scratch_db, make_embedded_client, *rights)
    page = await client.get("/c/vnp_cups")
    assert page.status_code != 200
    assert "blue" not in page.text
    stored = await scratch_db["vnp_cups"].find_one({})
    assert stored is not None
    one = await client.get(f"/c/vnp_cups/d/{stored['_id']}")
    assert one.status_code != 200
    assert "blue" not in one.text
    gone = await client.post(
        "/c/vnp_cups/delete", data={"ids": [str(stored["_id"])]}
    )
    assert gone.status_code >= 400
    assert await scratch_db["vnp_cups"].count_documents({}) == 1
    stats = await client.get("/c/vnp_cups/stats", params={"field": "colour"})
    assert stats.status_code in (400, 404)
    assert "blue" not in stats.text
