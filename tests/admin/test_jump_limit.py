"""Feature tests: /jump never says "no document" about collections it did not search (BEANI-1466)."""

from __future__ import annotations

import re
from collections.abc import Callable
from html import unescape
from typing import Any

import pytest
from bson import ObjectId
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.admin._shell import MAX_JUMP_COLLECTIONS
from tests.support.admin import (
    AdminClient,
    failpoint_database,
    open_admin_client,
)
from tests.support.database import init_on
from tests.support.failpoint import failpoint

pytestmark = pytest.mark.feature


class PeopleRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "people"


MODELS: tuple[type[Document], ...] = (PeopleRow,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


def _alert_message(page: str) -> str:
    """The text of the red notice only: the rest of the page holds the random
    name of the scratch database."""
    found = re.search(r'role="alert">\s*<span>(.*?)</span>', page, re.DOTALL)
    assert found is not None, "the page has no refusal notice"
    return unescape(found.group(1))


def _collection_model(collection: str) -> type[Document]:
    settings = type(
        "Settings",
        (),
        {
            "name": collection,
            "__module__": __name__,
            "__qualname__": f"{collection}.Settings",
        },
    )
    return type(
        collection,
        (Document,),
        {
            "__module__": __name__,
            "__qualname__": collection,
            "__annotations__": {"label": str},
            "label": "",
            "Settings": settings,
        },
    )


async def _panel_with_many_collections(
    db: AsyncDatabase[Any], make_client: Callable[..., Any], extra: int
) -> tuple[AdminClient, list[str]]:
    letters = "abcdefghijklmnopqrstuvwxyz"
    # names without digits, so the limit as a number is not in the page by chance
    names = [
        f"coll_{letters[number // 26]}{letters[number % 26]}"
        for number in range(MAX_JUMP_COLLECTIONS + extra)
    ]
    models = [_collection_model(name) for name in names]
    await init_on(db, *models, skip_indexes=True)
    for name in names:
        await db[name].insert_one({"label": name})
    return await make_client(models=models), names


async def test_a_search_that_stopped_at_the_limit_says_how_far_it_went(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client, names = await _panel_with_many_collections(
        scratch_db, make_client, extra=5
    )
    # the control: a document of the first collections is found
    near = ObjectId()
    await scratch_db[names[0]].insert_one({"_id": near})
    found = await client.get("/jump", params={"go": str(near)})
    assert found.status_code == 303
    assert found.headers["location"] == f"/c/{names[0]}/d/{near}"

    far = ObjectId()
    await scratch_db[names[-1]].insert_one({"_id": far})
    answer = await client.get("/jump", params={"go": str(far)})
    assert answer.status_code == 404
    assert (
        f"No collection is called or starts like '{far}', and no document "
        f"has that id in the first {MAX_JUMP_COLLECTIONS} of the "
        f"{len(names)} collections you can open."
    ) in unescape(answer.text)


async def test_a_database_fault_while_searching_for_an_id_is_a_503() -> None:
    async with failpoint_database("jump_find_fault") as db:
        await init_on(db, PeopleRow, skip_indexes=True)
        await db["people"].insert_one({"name": "Ann"})
        async with (
            open_admin_client(db, models=[PeopleRow]) as up,
            failpoint(
                db.client,
                data={"failCommands": ["find"], "errorCode": 2},
            ),
        ):
            reply = await up.get("/jump", params={"go": str(ObjectId())})
    assert reply.status_code == 503
    assert "The database cannot be reached" in reply.text
    assert "Nothing found" not in reply.text
    assert "no document has that id" not in reply.text


async def test_with_few_collections_the_refusal_does_not_name_a_limit(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    for name in ("alpha", "beta"):
        await scratch_db[name].insert_one({"label": name})
    client = await make_client()
    missing = str(ObjectId())
    answer = await client.get("/jump", params={"go": missing})
    assert answer.status_code == 404
    assert (
        f"No collection is called or starts like '{missing}', and no document "
        "has that id in the collections you can open."
    ) in unescape(answer.text)
    # the id the page repeats may hold the digits by chance
    message = _alert_message(answer.text)
    assert str(MAX_JUMP_COLLECTIONS) not in message.replace(missing, "")


async def test_exactly_the_limit_of_collections_is_searched_whole(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client, _ = await _panel_with_many_collections(
        scratch_db, make_client, extra=0
    )
    missing = str(ObjectId())
    answer = await client.get("/jump", params={"go": missing})
    assert answer.status_code == 404
    assert (
        "and no document has that id in the collections you can open."
    ) in unescape(answer.text)
