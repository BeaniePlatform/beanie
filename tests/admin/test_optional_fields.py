"""An optional field is set to null by its own control, a blank text stays empty text, saves keep stored values."""

from __future__ import annotations

import datetime as dt
import html as unescape
import re
from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum
from typing import Any

import pytest
from bson import Decimal128
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import Link
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, AdminClient
from tests.support.admin_flow import edit_inline, editable_fields
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
BORN = dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC)


class Profile(Document):
    name: str
    nickname: str | None = None
    age: int | None = None
    balance: Decimal | None = None
    born_at: dt.datetime | None = None
    flag: bool | None = None

    class Settings:
        name = "optional_profiles"
        use_state_management = True


class Chore(Document):
    title: str
    note: str | None = None
    score: int | None = None

    class Settings:
        name = "optional_chores"
        use_state_management = True
        keep_nulls = False


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


class Address(BaseModel):
    city: str


class Rich(Document):
    title: str
    color: Color | None = None
    home: Address | None = None
    friend: Link[Profile] | None = None
    tags: list[str] | None = None

    class Settings:
        name = "optional_rich"
        use_state_management = True


class Fresh(Document):
    title: str

    class Settings:
        name = "optional_fresh"


MODELS: tuple[type[Document], ...] = (Profile, Chore, Rich, Fresh)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


def _hidden(page: str, name: str) -> str:
    found = re.search(rf'name="{name}" value="([^"]*)"', page)
    assert found, page[:600]
    return unescape.unescape(found.group(1))


async def _edit(
    client: AdminClient,
    collection: str,
    doc_id: Any,
    nulls: tuple[str, ...] = (),
    /,
    **changes: str,
) -> dict[str, Any]:
    """Type the changes into the pencils of the page and use the null control
    of `nulls`: the result entry of the save."""
    return await edit_inline(client, collection, doc_id, changes, null=nulls)


async def _inline(
    client: AdminClient,
    collection: str,
    doc_id: Any,
    name: str,
    old: str,
    new: str,
    null: bool = False,
) -> dict[str, Any]:
    response = await client.post(
        f"/c/{collection}/inline",
        json={
            "documents": [
                {
                    "id": str(doc_id),
                    "fields": [
                        {"name": name, "old": old, "new": new, "null": null}
                    ],
                }
            ]
        },
        headers=TOKEN,
    )
    assert response.status_code == 200, response.text
    (result,) = response.json()["results"]
    return result


async def _profile(db: AsyncDatabase[Any]) -> Any:
    await db["optional_profiles"].insert_one(
        {
            "name": "Ann",
            "nickname": "Annie",
            "age": 30,
            "balance": Decimal128("12.50"),
            "born_at": BORN,
            "flag": True,
        }
    )
    row = await db["optional_profiles"].find_one()
    assert row is not None
    return row["_id"]


@pytest.mark.parametrize(
    "name", ["nickname", "age", "balance", "born_at", "flag"]
)
async def test_the_null_control_sets_an_optional_field_to_null(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any], name: str
) -> None:
    client = await make_client()
    doc_id = await _profile(scratch_db)
    saved = await _edit(client, "optional_profiles", doc_id, (name,))
    assert saved["status"] == "saved", saved
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    assert name in row
    assert row[name] is None
    assert row["name"] == "Ann"


async def test_the_null_control_follows_the_model_where_nulls_are_not_kept(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    """A model that keeps no nulls stores no null: the value is gone, as it is
    for every other writer of the model."""
    client = await make_client()
    await scratch_db["optional_chores"].insert_one(
        {"title": "Fix", "note": "n", "score": 3}
    )
    row = await scratch_db["optional_chores"].find_one()
    assert row is not None
    saved = await _edit(
        client, "optional_chores", row["_id"], ("note", "score")
    )
    assert saved["status"] == "saved", saved
    after = await scratch_db["optional_chores"].find_one()
    assert after is not None
    assert after.get("note") is None
    assert after.get("score") is None
    assert after["title"] == "Fix"


async def test_a_blank_text_in_an_optional_text_field_is_an_empty_text(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    doc_id = await _profile(scratch_db)
    saved = await _edit(client, "optional_profiles", doc_id, nickname="")
    assert saved["status"] == "saved", saved
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    assert row["nickname"] == ""


@pytest.mark.parametrize("name", ["age", "balance", "born_at", "flag"])
async def test_a_blank_value_is_not_a_null_in_an_optional_non_text_field(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any], name: str
) -> None:
    client = await make_client()
    doc_id = await _profile(scratch_db)
    before = await scratch_db["optional_profiles"].find_one()
    answer = await _edit(client, "optional_profiles", doc_id, **{name: ""})
    assert answer["status"] == "unchanged", answer
    assert await scratch_db["optional_profiles"].find_one() == before


@pytest.mark.parametrize(
    "name, old",
    [
        ("nickname", "Annie"),
        ("age", "30"),
        ("balance", "12.50"),
        ("born_at", "2026-01-02 03:04:05"),
        ("flag", "true"),
    ],
)
async def test_an_inline_edit_sets_an_optional_field_to_null_with_the_control(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    name: str,
    old: str,
) -> None:
    client = await make_client()
    doc_id = await _profile(scratch_db)
    result = await _inline(
        client, "optional_profiles", doc_id, name, old, "", null=True
    )
    assert result["status"] == "saved", result
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    assert row[name] is None


async def test_a_blank_inline_text_is_an_empty_text_and_a_blank_number_is_kept(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    doc_id = await _profile(scratch_db)
    text = await _inline(
        client, "optional_profiles", doc_id, "nickname", "Annie", ""
    )
    assert text["status"] == "saved", text
    number = await _inline(
        client, "optional_profiles", doc_id, "age", "30", ""
    )
    assert number["status"] == "unchanged", number
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    assert row["nickname"] == ""
    assert row["age"] == 30


async def test_an_inline_edit_that_keeps_a_null_changes_nothing(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_profiles"].insert_one(
        {"name": "Bob", "nickname": None, "age": None}
    )
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    for name in ("nickname", "age"):
        result = await _inline(
            client, "optional_profiles", row["_id"], name, "", "", null=True
        )
        assert result["status"] == "unchanged", result
    assert await scratch_db["optional_profiles"].find_one() == row


async def test_an_inline_edit_can_turn_a_null_text_into_an_empty_text(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_profiles"].insert_one(
        {"name": "Bob", "nickname": None}
    )
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    result = await _inline(
        client, "optional_profiles", row["_id"], "nickname", "", "", null=False
    )
    assert result["status"] == "saved", result
    after = await scratch_db["optional_profiles"].find_one()
    assert after is not None
    assert after["nickname"] == ""


async def test_the_page_offers_the_null_control_of_optional_fields_only(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_profiles"].insert_one(
        {"name": "Bob", "nickname": None, "age": 5}
    )
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    page = (await client.get(f"/c/optional_profiles/d/{row['_id']}")).text
    offered = editable_fields(page)
    nullable = {n for n, a in offered.items() if "data-nullable" in a}
    assert nullable == {"nickname", "age", "balance", "born_at", "flag"}
    assert "data-null" in offered["nickname"]
    assert "data-null" not in offered["age"]
    assert "data-null" in offered["balance"]
    assert "data-nullable" not in offered["name"]


async def test_a_save_that_touches_nothing_else_keeps_nulls_and_empty_texts(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    kept = {
        "nickname": None,
        "age": None,
        "balance": None,
        "born_at": None,
        "flag": None,
    }
    await scratch_db["optional_profiles"].insert_many(
        [
            {"name": "Nulls", **kept},
            {"name": "Empty", **{**kept, "nickname": ""}},
            {
                "name": "Full",
                "nickname": "Nick",
                "age": 3,
                "balance": Decimal128("1.5"),
                "born_at": BORN,
                "flag": False,
            },
            {"name": "Missing"},
        ]
    )
    before = {
        row["name"]: row
        async for row in scratch_db["optional_profiles"].find()
    }
    for name, row in before.items():
        saved = await _edit(
            client, "optional_profiles", row["_id"], name=name + "!"
        )
        assert saved["status"] == "saved", (name, saved)
    after = {
        row["name"]: row
        async for row in scratch_db["optional_profiles"].find()
    }
    for name, row in before.items():
        assert after[name + "!"] == {**row, "name": name + "!"}


async def test_a_field_the_document_lacks_is_a_null_that_a_save_leaves_missing(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_profiles"].insert_one({"name": "Ann"})
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    page = await client.get(f"/c/optional_profiles/d/{row['_id']}")
    assert "data-null" in editable_fields(page.text)["nickname"]
    saved = await _edit(client, "optional_profiles", row["_id"], name="Bo")
    assert saved["status"] == "saved", saved
    after = await scratch_db["optional_profiles"].find_one()
    assert after is not None
    assert after == {**row, "name": "Bo"}


@pytest.mark.parametrize("name", ["color", "home", "friend", "tags"])
async def test_the_null_control_sets_an_optional_enum_embedded_link_or_list_to_null(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any], name: str
) -> None:
    client = await make_client()
    friend = await scratch_db["optional_profiles"].insert_one({"name": "F"})
    await scratch_db["optional_rich"].insert_one(
        {
            "title": "R",
            "color": "red",
            "home": {"city": "Oslo"},
            "friend": {"$ref": "optional_profiles", "$id": friend.inserted_id},
            "tags": ["a"],
        }
    )
    row = await scratch_db["optional_rich"].find_one()
    assert row is not None
    page = await client.get(f"/c/optional_rich/d/{row['_id']}")
    assert "data-nullable" in editable_fields(page.text)[name]
    saved = await _edit(client, "optional_rich", row["_id"], (name,))
    assert saved["status"] == "saved", saved
    after = await scratch_db["optional_rich"].find_one()
    assert after is not None
    assert after[name] is None
    assert {k: v for k, v in after.items() if k != name} == {
        k: v for k, v in row.items() if k != name
    }


async def test_a_save_keeps_the_nulls_of_enum_embedded_link_and_list_fields(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_rich"].insert_one(
        {
            "title": "R",
            "color": None,
            "home": None,
            "friend": None,
            "tags": None,
        }
    )
    row = await scratch_db["optional_rich"].find_one()
    assert row is not None
    saved = await _edit(client, "optional_rich", row["_id"], title="R2")
    assert saved["status"] == "saved", saved
    after = await scratch_db["optional_rich"].find_one()
    assert after == {**row, "title": "R2"}


async def test_the_inline_page_marks_null_fields(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_profiles"].insert_one(
        {"name": "Bob", "nickname": None, "age": 5}
    )
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    page = (await client.get(f"/c/optional_profiles/d/{row['_id']}")).text
    marks = {
        field: attrs
        for field, attrs in re.findall(r'data-field="([^"]*)"([^>]*)>', page)
        if field in ("nickname", "age")
    }
    assert re.search(r" data-null(?![a-z])", marks["nickname"])
    assert not re.search(r" data-null(?![a-z])", marks["age"])
    assert "data-nullable" in marks["age"]


async def test_the_new_form_and_a_copy_keep_nulls_and_empty_texts(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_profiles"].insert_one(
        {"name": "Src", "nickname": "", "age": None, "flag": None}
    )
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    page = await client.get(f"/c/optional_profiles/new?copy={row['_id']}")
    assert page.status_code == 200
    text = re.search(
        r'<textarea[^>]*name="document"[^>]*>(.*?)</textarea>', page.text, re.S
    )
    assert text, page.text[:600]
    saved = await client.post(
        "/c/optional_profiles/new/save",
        data={
            "mode": "json",
            "document": unescape.unescape(text.group(1)).lstrip("\n"),
        },
        headers=TOKEN,
    )
    assert saved.status_code == 303, saved.text[:800]
    copies = [
        r
        async for r in scratch_db["optional_profiles"].find(
            {"_id": {"$ne": row["_id"]}}
        )
    ]
    assert len(copies) == 1
    assert {k: copies[0][k] for k in row if k != "_id"} == {
        k: v for k, v in row.items() if k != "_id"
    }


async def test_a_field_that_is_null_can_be_filled_in_again(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_profiles"].insert_one(
        {"name": "Bob", "nickname": None, "age": None, "balance": None}
    )
    row = await scratch_db["optional_profiles"].find_one()
    assert row is not None
    saved = await _edit(
        client,
        "optional_profiles",
        row["_id"],
        (),
        nickname="Bobby",
        age="41",
        balance="3.25",
    )
    assert saved["status"] == "saved", saved
    after = await scratch_db["optional_profiles"].find_one()
    assert after is not None
    assert after["nickname"] == "Bobby"
    assert after["age"] == 41
    assert after["balance"] == Decimal128("3.25")


async def test_a_field_the_document_does_not_have_can_be_set(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_chores"].insert_one({"title": "Fix"})
    row = await scratch_db["optional_chores"].find_one()
    assert row is not None
    page = await client.get(f"/c/optional_chores/d/{row['_id']}")
    assert {"note", "score"} <= set(editable_fields(page.text))
    saved = await _edit(
        client,
        "optional_chores",
        row["_id"],
        note="urgent",
        score="7",
    )
    assert saved["status"] == "saved", saved
    after = await scratch_db["optional_chores"].find_one()
    assert after is not None
    assert after["note"] == "urgent"
    assert after["score"] == 7


async def test_an_inline_edit_sets_a_field_the_document_does_not_have(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await scratch_db["optional_chores"].insert_one({"title": "Fix"})
    row = await scratch_db["optional_chores"].find_one()
    assert row is not None
    result = await _inline(
        client, "optional_chores", row["_id"], "score", "", "9"
    )
    assert result["status"] == "saved", result
    after = await scratch_db["optional_chores"].find_one()
    assert after is not None
    assert after["score"] == 9


async def test_the_first_document_of_a_collection_with_none_can_be_added(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    assert "optional_fresh" not in await scratch_db.list_collection_names()
    assert (await client.get("/c/optional_fresh")).status_code == 200
    assert (await client.get("/c/optional_fresh/new")).status_code == 200
    saved = await client.post(
        "/c/optional_fresh/new/save",
        data={"mode": "json", "document": '{"title": "first"}'},
        headers=TOKEN,
    )
    assert saved.status_code == 303, saved.text[:600]
    assert await scratch_db["optional_fresh"].count_documents({}) == 1
    assert "first" in (await client.get("/c/optional_fresh")).text


async def test_the_word_null_in_a_number_points_at_the_null_control(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    doc_id = await _profile(scratch_db)
    answer = await _edit(client, "optional_profiles", doc_id, age="null")
    assert answer["status"] == "error", answer
    assert (
        "age: not a valid number. To clear the field, tick Set to null."
        in " ".join(answer["errors"])
    )


@pytest.mark.parametrize(
    "collection, field, stored",
    [
        ("optional_profiles", "flag", True),
        ("optional_rich", "color", "red"),
    ],
)
async def test_a_blank_choice_for_a_null_choice_field_keeps_it_null(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    collection: str,
    field: str,
    stored: Any,
) -> None:
    """Sending the blank choice for a null value (its control stays ticked) changes nothing."""
    client = await make_client()
    await scratch_db[collection].insert_one(
        {("name" if field == "flag" else "title"): "A", field: None}
    )
    row = await scratch_db[collection].find_one()
    assert row is not None
    kept = await _inline(
        client, collection, row["_id"], field, "", "", null=True
    )
    assert kept["status"] == "unchanged", kept
    assert await scratch_db[collection].find_one() == row
    await scratch_db[collection].update_one(
        {"_id": row["_id"]}, {"$set": {field: stored}}
    )
    page = await client.get(f"/c/{collection}/d/{row['_id']}")
    assert editable_fields(page.text)[field]["data-old"] != ""
