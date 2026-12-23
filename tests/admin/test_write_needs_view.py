"""The panel refuses every write (add, change, delete, restore) on a collection
whose view the role does not hold, and offers none of them."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.platform.access import AccessRole, Collections, Principal
from tests.support.admin import EMBEDDED_TOKEN, SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Plate(Document):
    colour: str

    class Settings:
        name = "wvp_plates"
        use_soft_delete = True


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
    await init_on(scratch_db, Plate, skip_indexes=True)
    await scratch_db["wvp_plates"].insert_one({"colour": "blue"})
    return await make_embedded_client(models=[Plate], person=_person(*rights))


async def test_an_add_right_without_the_view_adds_nothing(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    client = await _client(scratch_db, make_embedded_client, Right.CREATE)
    page = await client.get("/c/wvp_plates/new")
    assert page.status_code >= 400
    saved = await client.post(
        "/c/wvp_plates/new/save", data={"json": '{"colour": "red"}'}
    )
    assert saved.status_code >= 400
    assert await scratch_db["wvp_plates"].count_documents({}) == 1


@pytest.mark.parametrize("right", [Right.EDIT, Right.DELETE])
async def test_a_change_or_delete_right_without_the_view_touches_nothing(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
    right: Right,
) -> None:
    client = await _client(scratch_db, make_embedded_client, right)
    stored = await scratch_db["wvp_plates"].find_one({})
    assert stored is not None
    one = f"/c/wvp_plates/d/{stored['_id']}"
    for path in ("/delete", "/restore"):
        got = await client.get(one + path)
        assert got.status_code >= 400
    for path in ("/delete", "/restore"):
        done = await client.post(one + path)
        assert done.status_code >= 400
    assert await scratch_db["wvp_plates"].find_one({}) == stored


async def test_an_edit_right_without_the_view_refuses_an_inline_save(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    client = await _client(scratch_db, make_embedded_client, Right.EDIT)
    stored = await scratch_db["wvp_plates"].find_one({})
    assert stored is not None
    reply = await client.post(
        "/c/wvp_plates/inline",
        json={
            "documents": [
                {
                    "id": str(stored["_id"]),
                    "fields": [
                        {"name": "colour", "old": "blue", "new": "red"}
                    ],
                }
            ]
        },
        headers=EMBEDDED_TOKEN,
    )
    assert reply.status_code == 404
    assert reply.headers["content-type"].startswith("application/json")
    assert await scratch_db["wvp_plates"].find_one({}) == stored


async def test_the_collection_gives_no_write_without_the_view(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    client = await _client(
        scratch_db, make_embedded_client, Right.CREATE, Right.EDIT
    )
    home = await client.get("/")
    assert "wvp_plates" not in home.text
