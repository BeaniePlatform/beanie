"""The panel edits a model without state management: the document is written
whole with `save()`, so the model still validates, checks its revision, keeps
its id, soft-deletes and writes the class it names."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import Save, SaveChanges, before_event
from beanie.platform.admin import ModelAdmin
from tests.support.admin import EMBEDDED_TOKEN, SessionClient
from tests.support.admin_flow import edit_inline
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = EMBEDDED_TOKEN
RAN: list[str] = []


class Crate(Document):
    label: str
    qty: int = Field(default=0, ge=0)

    class Settings:
        name = "ens_crates"
        use_revision = True
        use_soft_delete = True

    @before_event(Save)
    def on_save(self) -> None:
        RAN.append("save")

    @before_event(SaveChanges)
    def on_save_changes(self) -> None:
        RAN.append("save_changes")


class CrateAdmin(ModelAdmin):
    run_hooks = True


class Racing(Document):
    n: int = 0

    class Settings:
        name = "ens_racing"
        use_revision = True

    @before_event(Save)
    async def race(self) -> None:
        await Racing.find({"_id": self.id}).update({"$set": {"n": 99}})


class RacingAdmin(ModelAdmin):
    run_hooks = True


class Beast(Document):
    name: str = ""

    class Settings:
        name = "ens_beasts"
        is_root = True


class Wolf(Beast):
    pack: int = 1


class Lynx(Beast):
    lives: int = 9


@pytest.fixture
async def panel(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> tuple[SessionClient, AsyncDatabase[Any]]:
    RAN.clear()
    await init_on(scratch_db, Crate, Racing, Beast, Wolf, Lynx)
    client: SessionClient = await make_embedded_client(
        {"allow_hard_delete": True},
        models=[Crate, Racing, Beast, Wolf, Lynx],
        registry={Crate: CrateAdmin, Racing: RacingAdmin},
    )
    return client, scratch_db


async def _row(
    db: AsyncDatabase[Any], collection: str, **match: Any
) -> dict[str, Any]:
    found = await db[collection].find_one(match)
    assert found is not None
    return found


async def _save(
    client: SessionClient, collection: str, doc: dict[str, Any], **fields: str
) -> dict[str, Any]:
    """Change fields of one document in place; the result entry of the answer."""
    return await edit_inline(client, collection, doc["_id"], fields)


async def test_an_edit_is_written_with_save_and_its_save_hook(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await Crate(label="c", qty=1).insert()
    RAN.clear()
    doc = await _row(db, "ens_crates", label="c")
    saved = await _save(client, "ens_crates", doc, label="d")
    assert saved["status"] == "saved", saved
    row = await _row(db, "ens_crates", _id=doc["_id"])
    assert (row["label"], row["qty"]) == ("d", 1)
    assert row["_revision_id"] != doc["_revision_id"]
    assert RAN == ["save"]


async def test_the_model_refuses_an_invalid_value_and_nothing_is_written(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await Crate(label="c", qty=1).insert()
    doc = await _row(db, "ens_crates", label="c")
    refused = await _save(client, "ens_crates", doc, qty="-4")
    assert refused["status"] == "error"
    assert "qty" in " ".join(refused["errors"])
    assert "state management" not in " ".join(refused["errors"])
    assert (await _row(db, "ens_crates", _id=doc["_id"]))["qty"] == 1


async def test_a_posted_id_is_not_written(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await Crate(label="c").insert()
    doc = await _row(db, "ens_crates", label="c")
    reply = await client.post(
        "/c/ens_crates/inline",
        json={
            "documents": [
                {
                    "id": str(doc["_id"]),
                    "fields": [{"name": "_id", "old": "x", "new": "y"}],
                }
            ]
        },
        headers=TOKEN,
    )
    assert reply.json()["results"][0]["status"] != "saved"
    assert await db["ens_crates"].count_documents({"_id": doc["_id"]}) == 1


async def test_a_write_that_loses_a_race_is_a_conflict(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await Racing(n=1).insert()
    doc = await _row(db, "ens_racing", n=1)
    refused = await _save(client, "ens_racing", doc, n="2")
    assert refused["status"] == "conflict", refused
    assert (await _row(db, "ens_racing", _id=doc["_id"]))["n"] == 99


async def test_a_soft_delete_and_a_restore_keep_working(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await Crate(label="c").insert()
    doc = await _row(db, "ens_crates", label="c")
    gone = await client.post(
        f"/c/ens_crates/d/{doc['_id']}/delete", headers=TOKEN
    )
    assert gone.status_code == 303
    assert (await _row(db, "ens_crates", label="c"))["_deleted_at"] is not None
    back = await client.post(
        f"/c/ens_crates/d/{doc['_id']}/restore", headers=TOKEN
    )
    assert back.status_code == 303
    assert (await _row(db, "ens_crates", label="c"))["_deleted_at"] is None


async def test_an_edit_of_a_child_keeps_its_class(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await Wolf(name="grey").insert()
    await Lynx(name="red").insert()
    doc = await _row(db, "ens_beasts", name="grey")
    saved = await _save(client, "ens_beasts", doc, pack="4")
    assert saved["status"] == "saved", saved
    wolf = await _row(db, "ens_beasts", _id=doc["_id"])
    assert (wolf["_class_id"], wolf["pack"]) == ("Beast.Wolf", 4)
    lynx = await _row(db, "ens_beasts", name="red")
    assert lynx["lives"] == 9
