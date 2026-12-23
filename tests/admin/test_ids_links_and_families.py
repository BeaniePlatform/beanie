"""Links to any id type, UUID fields, families of classes with model options, and CSV columns."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from bson import Binary
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import Link
from beanie.platform.admin import ModelAdmin
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY
from tests.support.admin_flow import edit_inline, editable_fields
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
ANN = UUID("00000000-0000-0000-0000-0000000000a1")
BEN = UUID("00000000-0000-0000-0000-0000000000b2")


class IntOwner(Document):
    id: int
    name: str

    class Settings:
        name = "lk_int_owners"


class UuidOwner(Document):
    id: UUID
    name: str

    class Settings:
        name = "lk_uuid_owners"


class StrOwner(Document):
    id: str
    name: str

    class Settings:
        name = "lk_str_owners"


class IntPup(Document):
    name: str
    owner: Link[IntOwner]

    class Settings:
        name = "lk_int_pups"
        use_state_management = True


class UuidPup(Document):
    name: str
    owner: Link[UuidOwner]

    class Settings:
        name = "lk_uuid_pups"
        use_state_management = True


class StrPup(Document):
    name: str
    owner: Link[StrOwner]

    class Settings:
        name = "lk_str_pups"
        use_state_management = True


class Session(Document):
    label: str
    token_id: UUID

    class Settings:
        name = "lk_sessions"
        use_state_management = True


class Beast(Document):
    name: str = ""

    class Settings:
        name = "lk_beasts"
        is_root = True
        use_state_management = True


class Wolf(Beast):
    pack: int = 1


class Lynx(Beast):
    lives: int = 9


class BeastAdmin(ModelAdmin):
    list_display = ["name", "pack", "lives"]
    list_filter = ["pack"]
    search_fields = ["name"]
    ordering = ["-pack"]
    fields = ["name", "pack", "lives"]
    exclude = ["lives"]


class BeastPlainAdmin(ModelAdmin):
    list_display = ["name", "pack", "lives"]


class Ledger(Document):
    code: str
    amount: int = 0
    memo: str = ""

    class Settings:
        name = "lk_ledger"


class Plain(Document):
    code: str
    amount: int = 0
    memo: str = ""

    class Settings:
        name = "lk_plain"


class LedgerAdmin(ModelAdmin):
    list_display = ["memo", "code"]


MODELS: tuple[type[Document], ...] = (
    IntOwner,
    UuidOwner,
    StrOwner,
    IntPup,
    UuidPup,
    StrPup,
    Session,
    Beast,
    Wolf,
    Lynx,
    Ledger,
    Plain,
)
REGISTRY = {Beast: BeastAdmin, Ledger: LedgerAdmin}


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _linked(db: AsyncDatabase[Any]) -> None:
    """Two owners and one pup of each id type, the pup of the first owner."""
    await db["lk_int_owners"].insert_many(
        [{"_id": 42, "name": "Ann"}, {"_id": 43, "name": "Ben"}]
    )
    await db["lk_uuid_owners"].insert_many(
        [
            {"_id": Binary.from_uuid(ANN), "name": "Ann"},
            {"_id": Binary.from_uuid(BEN), "name": "Ben"},
        ]
    )
    await db["lk_str_owners"].insert_many(
        [{"_id": "ann.v2", "name": "Ann"}, {"_id": "ben.v2", "name": "Ben"}]
    )
    ref = {"$ref": "lk_int_owners", "$id": 42}
    await db["lk_int_pups"].insert_one({"name": "Rex", "owner": ref})
    await db["lk_uuid_pups"].insert_one(
        {
            "name": "Rex",
            "owner": {"$ref": "lk_uuid_owners", "$id": Binary.from_uuid(ANN)},
        }
    )
    await db["lk_str_pups"].insert_one(
        {"name": "Rex", "owner": {"$ref": "lk_str_owners", "$id": "ann.v2"}}
    )


LINKS = [
    ("lk_int_pups", "42", "43", "lk_int_owners"),
    ("lk_uuid_pups", str(ANN), str(BEN), "lk_uuid_owners"),
    ("lk_str_pups", "ann.v2", "ben.v2", "lk_str_owners"),
]


@pytest.mark.parametrize("pups, first, second, owners", LINKS)
async def test_the_page_of_a_document_with_a_link_to_any_id_type_opens(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    pups: str,
    first: str,
    second: str,
    owners: str,
) -> None:
    await _linked(scratch_db)
    client = await make_client()
    pup = await scratch_db[pups].find_one()
    assert pup is not None
    page = await client.get(f"/c/{pups}/d/{_text(pup['_id'])}")
    assert page.status_code == 200, page.text[:600]
    assert f"/c/{owners}/d/{first}" in page.text


@pytest.mark.parametrize("pups, first, second, owners", LINKS)
async def test_a_filter_by_a_link_to_any_id_type_finds_the_linked_documents(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    pups: str,
    first: str,
    second: str,
    owners: str,
) -> None:
    await _linked(scratch_db)
    client = await make_client()
    found = await client.get(f"/c/{pups}", params={"f": f"owner|is|{first}"})
    assert found.status_code == 200
    assert "Rex" in found.text
    other = await client.get(f"/c/{pups}", params={"f": f"owner|is|{second}"})
    assert other.status_code == 200
    assert "Rex" not in other.text


@pytest.mark.parametrize("pups, first, second, owners", LINKS)
async def test_a_link_can_be_pointed_at_another_document(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    pups: str,
    first: str,
    second: str,
    owners: str,
) -> None:
    await _linked(scratch_db)
    client = await make_client()
    pup = await scratch_db[pups].find_one()
    assert pup is not None
    saved = await edit_inline(
        client, pups, _text(pup["_id"]), {"owner": second}
    )
    assert saved["status"] == "saved", saved
    after = await scratch_db[pups].find_one()
    assert after is not None
    assert after["owner"].collection == owners
    assert _text(after["owner"].id) == second
    assert type(after["owner"].id) is type(pup["owner"].id)


def _text(value: Any) -> str:
    return str(value.as_uuid()) if isinstance(value, Binary) else str(value)


async def _session(db: AsyncDatabase[Any]) -> tuple[Any, UUID]:
    token = uuid4()
    await db["lk_sessions"].insert_one(
        {"label": "web", "token_id": Binary.from_uuid(token)}
    )
    row = await db["lk_sessions"].find_one()
    assert row is not None
    return row["_id"], token


async def test_a_filter_by_a_uuid_field_finds_the_document(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    _, token = await _session(scratch_db)
    found = await client.get(
        "/c/lk_sessions", params={"f": f"token_id|is|{token}"}
    )
    assert found.status_code == 200
    assert "web" in found.text
    none = await client.get(
        "/c/lk_sessions", params={"f": f"token_id|is|{uuid4()}"}
    )
    assert "web" not in none.text
    bad = await client.get(
        "/c/lk_sessions", params={"f": "token_id|is|not-a-uuid"}
    )
    assert "UUID" in bad.text


async def test_a_uuid_field_can_be_changed_in_place(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    doc_id, _ = await _session(scratch_db)
    first, second = uuid4(), uuid4()
    saved = await edit_inline(
        client, "lk_sessions", doc_id, {"token_id": str(first)}
    )
    assert saved["status"] == "saved", saved
    row = await scratch_db["lk_sessions"].find_one()
    assert row is not None
    assert row["token_id"] == Binary.from_uuid(first)
    inline = await client.post(
        "/c/lk_sessions/inline",
        json={
            "documents": [
                {
                    "id": str(doc_id),
                    "fields": [
                        {
                            "name": "token_id",
                            "old": str(first),
                            "new": str(second),
                        }
                    ],
                }
            ]
        },
        headers=TOKEN,
    )
    (result,) = inline.json()["results"]
    assert result["status"] == "saved", result
    row = await scratch_db["lk_sessions"].find_one()
    assert row is not None
    assert row["token_id"] == Binary.from_uuid(second)
    wrong = await edit_inline(
        client, "lk_sessions", doc_id, {"token_id": "nope"}
    )
    assert wrong["status"] == "error"
    assert "UUID" in " ".join(wrong["errors"])


async def test_a_model_option_can_name_a_field_of_a_child_class(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(registry=REGISTRY)
    await Wolf(name="ashen", pack=4).insert()
    await Lynx(name="ember", lives=7).insert()
    table = await client.get("/c/lk_beasts?view=table")
    assert table.status_code == 200, table.text[:600]
    for text in ("ashen", "ember", "pack", "lives"):
        assert text in table.text
    chips = await client.get("/c/lk_beasts", params={"f": "pack|is|4"})
    assert chips.status_code == 200
    assert "ashen" in chips.text
    assert "ember" not in chips.text
    searched = await client.get("/c/lk_beasts", params={"q": "ember"})
    assert "ember" in searched.text
    assert "ashen" not in searched.text


@pytest.mark.parametrize("registry", [{}, REGISTRY])
async def test_a_child_is_edited_by_its_fields_never_the_class_name(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    registry: dict[type[Document], type[ModelAdmin]],
) -> None:
    client = await make_client(registry=registry)
    await Wolf(name="ashen", pack=4).insert()
    row = await scratch_db["lk_beasts"].find_one({"name": "ashen"})
    assert row is not None
    page = await client.get(f"/c/lk_beasts/d/{row['_id']}")
    offered = editable_fields(page.text)
    assert "pack" in offered
    assert "_class_id" not in offered
    saved = await edit_inline(client, "lk_beasts", row["_id"], {"pack": "5"})
    assert saved["status"] == "saved", saved
    after = await scratch_db["lk_beasts"].find_one({"name": "ashen"})
    assert after is not None
    assert (after["_class_id"], after["pack"]) == (row["_class_id"], 5)
    refused = await client.post(
        "/c/lk_beasts/inline",
        json={
            "documents": [
                {
                    "id": str(row["_id"]),
                    "fields": [
                        {
                            "name": "_class_id",
                            "old": row["_class_id"],
                            "new": "Beast.Lynx",
                        }
                    ],
                }
            ]
        },
        headers=TOKEN,
    )
    (result,) = refused.json()["results"]
    assert result["status"] == "error", result
    kept = await scratch_db["lk_beasts"].find_one({"name": "ashen"})
    assert kept is not None
    assert kept["_class_id"] == row["_class_id"]


async def test_a_csv_file_has_the_columns_of_the_list_display(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(registry=REGISTRY)
    await Ledger(code="c1", amount=5, memo="rent").insert()
    page = await client.get("/c/lk_ledger/export?format=csv")
    assert page.status_code == 200
    rows = list(csv.reader(io.StringIO(page.text)))
    assert rows == [["memo", "code"], ["rent", "c1"]]
    chosen = await client.get("/c/lk_ledger/export?format=csv&cols=amount")
    assert list(csv.reader(io.StringIO(chosen.text)))[0] == ["amount"]


async def test_columns_asked_for_keep_the_order_they_were_asked_in(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(registry=REGISTRY)
    await Ledger(code="c1", amount=5, memo="rent").insert()
    page = await client.get(
        "/c/lk_ledger/export?format=csv&cols=memo&cols=code"
    )
    rows = list(csv.reader(io.StringIO(page.text)))
    assert rows == [["memo", "code"], ["rent", "c1"]]


@pytest.mark.parametrize("registry", [{}, {Beast: BeastPlainAdmin}])
async def test_a_child_offers_only_the_fields_of_its_own_class(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    registry: dict[type[Document], type[ModelAdmin]],
) -> None:
    client = await make_client(registry=registry)
    await Wolf(name="ashen", pack=4).insert()
    await Lynx(name="ember", lives=7).insert()
    wolf = await scratch_db["lk_beasts"].find_one({"name": "ashen"})
    lynx = await scratch_db["lk_beasts"].find_one({"name": "ember"})
    assert wolf is not None
    assert lynx is not None
    wolf_page = await client.get(f"/c/lk_beasts/d/{wolf['_id']}")
    lynx_page = await client.get(f"/c/lk_beasts/d/{lynx['_id']}")
    wolf_fields = editable_fields(wolf_page.text)
    lynx_fields = editable_fields(lynx_page.text)
    assert "pack" in wolf_fields
    assert "lives" not in wolf_fields
    assert "lives" in lynx_fields
    assert "pack" not in lynx_fields


async def test_an_inline_edit_cannot_set_a_field_of_another_class(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await Wolf(name="ashen", pack=4).insert()
    wolf = await scratch_db["lk_beasts"].find_one({"name": "ashen"})
    assert wolf is not None
    response = await client.post(
        "/c/lk_beasts/inline",
        json={
            "documents": [
                {
                    "id": str(wolf["_id"]),
                    "fields": [{"name": "lives", "old": "", "new": "3"}],
                }
            ]
        },
        headers=TOKEN,
    )
    (result,) = response.json()["results"]
    assert result["status"] == "error", result
    after = await scratch_db["lk_beasts"].find_one({"name": "ashen"})
    assert after is not None
    assert "lives" not in after


async def test_a_csv_file_of_a_model_without_list_display_follows_the_stored_order(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await Plain(code="c1", amount=5, memo="rent").insert()
    page = await client.get("/c/lk_plain/export?format=csv")
    header = next(csv.reader(io.StringIO(page.text)))
    assert header == ["_id", "code", "amount", "memo"]
    chosen = await client.get(
        "/c/lk_plain/export?format=csv&cols=memo&cols=code"
    )
    assert next(csv.reader(io.StringIO(chosen.text))) == ["memo", "code"]
