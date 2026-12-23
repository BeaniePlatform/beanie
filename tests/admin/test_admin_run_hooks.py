"""`ModelAdmin.run_hooks`: one switch for every write of the panel to a model.

It decides only whether the hooks run. One document is always written by
object (the model validates, a stale revision is refused): off, the hooks are
skipped; on, they run. Many documents at once go by query where the switch is
off (no hook, no validation) and by object where it is on. The switch is all
or nothing for one model, and another model of the same panel is not touched
by it.
"""

from __future__ import annotations

import datetime
import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from bson import ObjectId
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import (
    Delete,
    Insert,
    Restore,
    SaveChanges,
    before_event,
)
from beanie.exceptions import ModelAdminError
from beanie.platform.access import Mode
from beanie.platform.access._collection_rules import hooks_on
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._models import ModelCatalog
from tests.support.admin import EMBEDDED_TOKEN, SessionClient
from tests.support.admin_flow import edit_inline
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = EMBEDDED_TOKEN
RAN: list[str] = []
MARKED = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


class Stock(Document):
    """The model of the admin that turns the hooks on."""

    title: str
    qty: int = Field(default=0, ge=0)
    note: str | None = None

    class Settings:
        name = "rh_stock"
        use_revision = True
        use_state_management = True
        use_soft_delete = True

    @before_event(Insert)
    def on_insert(self) -> None:
        RAN.append("stock insert")
        if self.title == "forbidden":
            raise ValueError("password=hunter2")

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("stock change")
        if self.title == "forbidden":
            raise ValueError("password=hunter2")

    @before_event(Delete)
    def on_delete(self) -> None:
        RAN.append("stock delete")
        if self.title == "forbidden":
            raise ValueError("password=hunter2")

    @before_event(Restore)
    def on_restore(self) -> None:
        RAN.append("stock restore")
        if self.title == "forbidden":
            raise ValueError("password=hunter2")


class Shelf(Document):
    """The same shape under the default admin: the hooks stay off."""

    title: str
    qty: int = Field(default=0, ge=0)
    note: str | None = None

    class Settings:
        name = "rh_shelf"
        use_revision = True
        use_state_management = True
        use_soft_delete = True

    @before_event(Insert)
    def on_insert(self) -> None:
        RAN.append("shelf insert")

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("shelf change")

    @before_event(Delete)
    def on_delete(self) -> None:
        RAN.append("shelf delete")

    @before_event(Restore)
    def on_restore(self) -> None:
        RAN.append("shelf restore")


class Bare(Document):
    """A model without state management."""

    title: str

    class Settings:
        name = "rh_bare"


class Plain(Document):
    """A model without state management, under the default admin."""

    title: str

    class Settings:
        name = "rh_plain"


class Racing(Document):
    title: str
    n: int = 0

    class Settings:
        name = "rh_racing"
        use_revision = True
        use_state_management = True

    @before_event(SaveChanges)
    async def race(self) -> None:
        # someone else writes the row between the load and the save
        await Racing.find({"_id": self.id}).update({"$set": {"n": 99}})


class Drifting(Document):
    """A hook that leaves the document in a state the model refuses."""

    qty: int = Field(default=1, ge=0)

    class Settings:
        name = "rh_drifting"
        use_state_management = True

    @before_event(SaveChanges)
    def drift(self) -> None:
        self.qty = -1


class StockAdmin(ModelAdmin):
    run_hooks = True


class BareAdmin(ModelAdmin):
    run_hooks = True


class RacingAdmin(ModelAdmin):
    run_hooks = True


class DriftingAdmin(ModelAdmin):
    run_hooks = True


@pytest.fixture(autouse=True)
def _quiet() -> None:
    RAN.clear()


@pytest.fixture
async def panel(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> tuple[SessionClient, AsyncDatabase[Any]]:
    await init_on(scratch_db, Stock, Shelf, Bare, Plain, Racing, Drifting)
    client: SessionClient = await make_embedded_client(
        {"allow_hard_delete": True},
        models=[Stock, Shelf, Bare, Plain, Racing, Drifting],
        registry={
            Stock: StockAdmin,
            Bare: BareAdmin,
            Racing: RacingAdmin,
            Drifting: DriftingAdmin,
        },
    )
    return client, scratch_db


async def _row(
    db: AsyncDatabase[Any], collection: str, **match: Any
) -> dict[str, Any]:
    found = await db[collection].find_one(match)
    assert found is not None
    return found


async def _seed(
    db: AsyncDatabase[Any], document: Document, **raw: Any
) -> dict[str, Any]:
    """A document written through its model (so its revision is a real one),
    then given the stored values the test needs (raw, as the database holds
    them). The hooks of the seeding are not counted."""
    name = type(document).beanie_model.collection_name
    assert name is not None
    made = await document.insert()
    RAN.clear()
    if raw:
        await db[name].update_one({"_id": made.id}, {"$set": raw})
    return await _row(db, name, _id=made.id)


async def _save(
    client: SessionClient, collection: str, doc: dict[str, Any], **fields: str
) -> dict[str, Any]:
    """Change fields of one document in place, as a person does on its page;
    the result entry of the answer."""
    return await edit_inline(client, collection, doc["_id"], fields)


async def _confirmation(
    client: SessionClient, collection: str, doc: dict[str, Any], saved: Any
) -> str:
    """The page of a document with the confirmation a save asks for."""
    assert saved["status"] == "saved", saved
    page = await client.get(
        f"/c/{collection}/d/{doc['_id']}?flash={saved['flash']}"
    )
    assert page.status_code == 200
    return page.text


async def _journal(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [
        entry
        async for entry in db[journal_collection("_beanie_admin")].find(
            {"security": False}
        )
    ]


async def _flash(client: SessionClient, response: Any) -> str:
    assert response.status_code == 303, re.sub(
        r"\s+", " ", re.sub(r"<[^>]+>", " ", response.text)
    )[-400:]
    page = await client.get(response.headers["location"])
    assert page.status_code == 200
    return str(page.text)


# ---------------------------------------------------------------- the switch


def test_the_switch_is_off_by_default() -> None:
    assert ModelAdmin().run_hooks is False
    assert StockAdmin().run_hooks is True


def test_a_switch_that_is_not_a_bool_stops_the_start_with_a_hint() -> None:
    class Wrong(ModelAdmin):
        run_hooks: Any = "yes"

    with pytest.raises(ModelAdminError, match="run_hooks") as refused:
        ModelCatalog.build([Stock], {Stock: Wrong})
    assert "run_hooks = True" in str(refused.value.beanie_hint)


def test_the_rules_name_the_collections_that_run_hooks() -> None:
    state = AdminState(AdminConfig())
    state.models = ModelCatalog.build(
        [Stock, Shelf], {Stock: StockAdmin, Shelf: ModelAdmin}
    )
    assert hooks_on(state.rules()) == frozenset({"rh_stock"})


# ------------------------------------------------------------- hooks off


async def test_off_an_edit_goes_by_object_the_hooks_are_skipped_and_the_revision_moves(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Shelf(title="first"))
    saved = await _save(client, "rh_shelf", doc, qty="7")
    page = await _confirmation(client, "rh_shelf", doc, saved)
    row = await _row(db, "rh_shelf", title="first")
    assert row["qty"] == 7
    assert row["_revision_id"] != doc["_revision_id"]
    assert RAN == []
    assert "by object" in page
    assert "hooks of the model were skipped" in page
    [entry] = await _journal(db)
    assert entry["detail"]["way"] == "object"


async def test_off_an_inline_edit_goes_by_object_the_hooks_are_skipped(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Shelf(title="first"))
    reply = await client.post(
        "/c/rh_shelf/inline",
        json={
            "documents": [
                {
                    "id": str(doc["_id"]),
                    "fields": [{"name": "qty", "old": "0", "new": "4"}],
                }
            ]
        },
        headers=TOKEN,
    )
    assert reply.json()["results"][0]["status"] == "saved"
    row = await _row(db, "rh_shelf", title="first")
    assert row["qty"] == 4
    assert row["_revision_id"] != doc["_revision_id"]
    assert RAN == []
    [entry] = await _journal(db)
    assert entry["detail"]["way"] == "object"


async def test_off_a_delete_goes_by_query_and_a_restore_brings_it_back(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Shelf(title="first"))
    gone = await client.post(
        f"/c/rh_shelf/d/{doc['_id']}/delete", headers=TOKEN
    )
    assert "Deleted by query" in await _flash(client, gone)
    marked = await _row(db, "rh_shelf", title="first")
    assert marked["_deleted_at"] is not None
    back = await client.post(
        f"/c/rh_shelf/d/{doc['_id']}/restore", headers=TOKEN
    )
    assert "Restored" in await _flash(client, back)
    live = await _row(db, "rh_shelf", title="first")
    assert live["_deleted_at"] is None
    assert RAN == []
    ways = {
        entry["action"]: entry["detail"]["way"] for entry in await _journal(db)
    }
    assert ways == {"delete": "query", "restore": "query"}


async def test_off_a_stored_document_that_does_not_fit_the_model_is_deleted_and_restored(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await db["rh_shelf"].insert_one({"title": 7, "qty": -5, "stray": 1})
    doc = await _row(db, "rh_shelf", stray=1)
    gone = await client.post(
        f"/c/rh_shelf/d/{doc['_id']}/delete", headers=TOKEN
    )
    assert gone.status_code == 303
    assert (await _row(db, "rh_shelf", stray=1))["_deleted_at"] is not None
    back = await client.post(
        f"/c/rh_shelf/d/{doc['_id']}/restore", headers=TOKEN
    )
    assert back.status_code == 303
    assert (await _row(db, "rh_shelf", stray=1))["_deleted_at"] is None


async def test_off_an_insert_validates_and_runs_no_hook(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await _seed(db, Shelf(title="other"))
    refused = await client.post(
        "/c/rh_shelf/new/save",
        data={
            "mode": "json",
            "document": json.dumps({"title": "bad", "qty": -1}),
        },
        headers=TOKEN,
    )
    assert refused.status_code == 400
    assert await db["rh_shelf"].count_documents({}) == 1
    added = await client.post(
        "/c/rh_shelf/new/save",
        data={
            "mode": "json",
            "document": json.dumps({"title": "new", "qty": 2}),
        },
        headers=TOKEN,
    )
    page = await _flash(client, added)
    assert "by object" in page
    assert "hooks of the model were skipped" in page
    assert (await _row(db, "rh_shelf", title="new"))["qty"] == 2
    assert RAN == []


# -------------------------------------------------------------- hooks on


async def test_on_an_edit_goes_by_object_and_the_hook_runs(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Stock(title="first"))
    saved = await _save(client, "rh_stock", doc, qty="7")
    page = await _confirmation(client, "rh_stock", doc, saved)
    row = await _row(db, "rh_stock", title="first")
    assert row["qty"] == 7
    assert row["_revision_id"] != doc["_revision_id"]
    assert RAN == ["stock change"]
    assert "by object" in page
    assert "hooks of the model ran" in page
    [entry] = await _journal(db)
    assert entry["detail"]["way"] == "object"


async def test_on_an_inline_edit_goes_by_object(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Stock(title="first"))
    reply = await client.post(
        "/c/rh_stock/inline",
        json={
            "documents": [
                {
                    "id": str(doc["_id"]),
                    "fields": [{"name": "qty", "old": "0", "new": "4"}],
                }
            ]
        },
        headers=TOKEN,
    )
    assert reply.json()["results"][0]["status"] == "saved"
    assert (await _row(db, "rh_stock", title="first"))["qty"] == 4
    assert RAN == ["stock change"]
    [entry] = await _journal(db)
    assert entry["detail"]["way"] == "object"


async def test_on_a_value_the_model_refuses_is_shown_and_nothing_is_saved(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Stock(title="first"))
    refused = await _save(client, "rh_stock", doc, qty="-5")
    assert refused["status"] == "error"
    assert "greater than or equal to 0" in " ".join(refused["errors"])
    assert await _row(db, "rh_stock", title="first") == doc
    assert RAN == []


async def test_on_a_hook_that_stops_the_write_is_shown_without_its_text(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Stock(title="first"))
    refused = await _save(client, "rh_stock", doc, title="forbidden")
    assert refused["status"] == "error"
    assert "stopped the write (ValueError)" in " ".join(refused["errors"])
    assert "hunter2" not in " ".join(refused["errors"])
    assert (await _row(db, "rh_stock", _id=doc["_id"]))["title"] == "first"
    [entry] = await _journal(db)
    assert entry["status"] == "failed"


async def test_on_a_stale_revision_in_place_says_conflict(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Racing(title="first"))
    stale = await _save(client, "rh_racing", doc, title="second")
    assert stale["status"] == "conflict", stale
    assert stale["conflicts"][0]["name"] == "title"
    assert (await _row(db, "rh_racing", _id=doc["_id"]))["n"] == 99


async def test_on_a_model_without_state_management_the_edit_is_written(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await db["rh_bare"].insert_one({"title": "first"})
    doc = await _row(db, "rh_bare", title="first")
    saved = await _save(client, "rh_bare", doc, title="second")
    assert saved["status"] == "saved", saved
    assert (await _row(db, "rh_bare", _id=doc["_id"]))["title"] == "second"


async def test_on_a_broken_field_nobody_touched_refuses_the_edit(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    stock = await _seed(db, Stock(title="first"), qty=-3)
    shelf = await _seed(db, Shelf(title="first"), qty=-3)
    refused = await _save(client, "rh_stock", stock, title="second")
    assert refused["status"] == "error"
    assert "qty" in " ".join(refused["errors"])
    assert (await _row(db, "rh_stock", _id=stock["_id"]))["title"] == "first"
    # the same whole-document check where the hooks are skipped
    also = await _save(client, "rh_shelf", shelf, title="second")
    assert also["status"] == "error"
    assert "qty" in " ".join(also["errors"])
    assert (await _row(db, "rh_shelf", _id=shelf["_id"]))["title"] == "first"


async def test_on_a_delete_and_a_restore_go_by_object(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Stock(title="first"))
    gone = await client.post(
        f"/c/rh_stock/d/{doc['_id']}/delete", headers=TOKEN
    )
    assert "by object" in await _flash(client, gone)
    assert (await _row(db, "rh_stock", title="first"))[
        "_deleted_at"
    ] is not None
    back = await client.post(
        f"/c/rh_stock/d/{doc['_id']}/restore", headers=TOKEN
    )
    assert "by object" in await _flash(client, back)
    assert (await _row(db, "rh_stock", title="first"))["_deleted_at"] is None
    assert RAN == ["stock delete", "stock restore"]
    ways = {
        entry["action"]: entry["detail"]["way"] for entry in await _journal(db)
    }
    assert ways == {"delete": "object", "restore": "object"}


async def test_on_a_hook_that_stops_a_delete_leaves_the_document(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Stock(title="x"), title="forbidden")
    refused = await client.post(
        f"/c/rh_stock/d/{doc['_id']}/delete", headers=TOKEN
    )
    assert refused.status_code == 400
    assert "stopped the write (ValueError)" in refused.text
    assert (await _row(db, "rh_stock", _id=doc["_id"])).get(
        "_deleted_at"
    ) is None


async def test_on_an_insert_runs_the_insert_hook(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await _seed(db, Stock(title="other"))
    added = await client.post(
        "/c/rh_stock/new/save",
        data={
            "mode": "json",
            "document": json.dumps({"title": "new", "qty": 2}),
        },
        headers=TOKEN,
    )
    page = await _flash(client, added)
    assert "by object" in page
    assert RAN == ["stock insert"]
    assert (await _row(db, "rh_stock", title="new"))["qty"] == 2


# ------------------------------------------------------ all or nothing


async def test_a_model_without_the_switch_is_not_touched_by_another(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    stock = await _seed(db, Stock(title="first"))
    shelf = await _seed(db, Shelf(title="first"))
    await _save(client, "rh_stock", stock, qty="2")
    await _save(client, "rh_shelf", shelf, qty="2")
    assert RAN == ["stock change"]


async def test_a_deleted_document_shows_a_restore_button_to_who_may_delete(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Shelf(title="first"), _deleted_at=MARKED)
    page = await client.get(f"/c/rh_shelf/d/{doc['_id']}?deleted=1")
    assert page.status_code == 200
    assert f"/c/rh_shelf/d/{doc['_id']}/restore" in page.text
    live = await _seed(db, Shelf(title="live"))
    plain = await client.get(f"/c/rh_shelf/d/{live['_id']}")
    assert "/restore" not in plain.text


# ----------------------------------------------------- the other ways to fail


async def test_on_a_value_the_hook_leaves_unreadable_the_page_says_it_was_written(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Drifting(qty=1))
    answer = await _save(client, "rh_drifting", doc, qty="2")
    assert answer["status"] == "error"
    text = " ".join(answer["errors"])
    assert "was written, but the stored value no longer fits" in text
    assert "no longer fits the model" in text


async def test_on_a_hook_that_stops_an_insert_adds_nothing(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await _seed(db, Stock(title="other"))
    refused = await client.post(
        "/c/rh_stock/new/save",
        data={"mode": "json", "document": json.dumps({"title": "forbidden"})},
        headers=TOKEN,
    )
    assert refused.status_code == 400
    assert "stopped the write (ValueError)" in refused.text
    assert "hunter2" not in refused.text
    assert await db["rh_stock"].count_documents({}) == 1


async def test_on_a_delete_of_several_goes_by_object_and_runs_each_hook(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await _seed(db, Stock(title="dup"))
    await _seed(db, Stock(title="dup"))
    await _seed(db, Stock(title="keep"))
    gone = await client.post(
        "/c/rh_stock/delete",
        data={
            "f": "title|is|dup",
            "confirm_count": "2",
            "expected_live": "2",
        },
        headers=TOKEN,
    )
    assert "by object" in await _flash(client, gone)
    assert RAN == ["stock delete", "stock delete"]
    assert await db["rh_stock"].count_documents({"_deleted_at": None}) == 1


async def test_off_a_delete_of_several_stays_by_query_and_runs_no_hook(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await _seed(db, Shelf(title="dup"))
    await _seed(db, Shelf(title="dup"))
    await _seed(db, Shelf(title="keep"))
    gone = await client.post(
        "/c/rh_shelf/delete",
        data={
            "f": "title|is|dup",
            "confirm_count": "2",
            "expected_live": "2",
        },
        headers=TOKEN,
    )
    page = await _flash(client, gone)
    assert "by query" in page
    assert RAN == []
    assert await db["rh_shelf"].count_documents({"_deleted_at": None}) == 1
    [entry] = await _journal(db)
    assert entry["detail"]["way"] == "query"


async def test_off_a_model_without_state_management_the_edit_is_written(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await db["rh_plain"].insert_one({"title": "first"})
    doc = await _row(db, "rh_plain", title="first")
    saved = await _save(client, "rh_plain", doc, title="second")
    assert saved["status"] == "saved", saved
    assert (await _row(db, "rh_plain", _id=doc["_id"]))["title"] == "second"


async def test_on_a_permanent_delete_goes_by_object(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Stock(title="first"))
    gone = await client.post(
        f"/c/rh_stock/d/{doc['_id']}/delete",
        data={"hard": "1", "confirm_word": "delete"},
        headers=TOKEN,
    )
    assert gone.status_code == 303
    assert RAN == ["stock delete"]
    assert await db["rh_stock"].count_documents({}) == 0


# ------------------------------------------------------------ the restore


async def test_a_restore_of_a_document_that_does_not_exist_is_a_404(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    await _seed(db, Shelf(title="other"))
    missing = await client.post(
        f"/c/rh_shelf/d/{ObjectId()}/restore", headers=TOKEN
    )
    assert missing.status_code == 404


async def test_on_a_hook_that_stops_a_restore_the_document_stays_deleted(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(
        db, Stock(title="x"), title="forbidden", _deleted_at=MARKED
    )
    refused = await client.post(
        f"/c/rh_stock/d/{doc['_id']}/restore", headers=TOKEN
    )
    assert refused.status_code == 400
    assert "stopped the write (ValueError)" in refused.text
    assert "hunter2" not in refused.text
    stored = await _row(db, "rh_stock", _id=doc["_id"])
    assert stored["_deleted_at"] is not None


async def test_a_restore_of_a_live_document_says_there_is_nothing_to_restore(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Shelf(title="first"))
    refused = await client.post(
        f"/c/rh_shelf/d/{doc['_id']}/restore", headers=TOKEN
    )
    assert refused.status_code == 400
    assert "There is nothing to restore" in refused.text


async def test_a_restore_in_a_collection_without_soft_delete_is_refused(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await _seed(db, Bare(title="first"))
    refused = await client.post(
        f"/c/rh_bare/d/{doc['_id']}/restore", headers=TOKEN
    )
    assert refused.status_code == 400
    assert "There is nothing to restore" in refused.text


async def test_a_restore_needs_the_right_to_delete(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, Shelf)
    doc = await _seed(scratch_db, Shelf(title="first"), _deleted_at=MARKED)
    client: SessionClient = await make_embedded_client(
        {"mode": Mode.NO_DELETE}, models=[Shelf]
    )
    refused = await client.post(
        f"/c/rh_shelf/d/{doc['_id']}/restore", headers=TOKEN
    )
    assert refused.status_code == 403
    page = await client.get(f"/c/rh_shelf/d/{doc['_id']}?deleted=1")
    assert "/restore" not in page.text
    assert (await _row(scratch_db, "rh_shelf", _id=doc["_id"]))[
        "_deleted_at"
    ] is not None
