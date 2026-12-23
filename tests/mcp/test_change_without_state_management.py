"""A model without state management is changed by object through the `change`
tool: only the changed fields are written atomically under the guard filter, so
the model still validates, checks its revision, keeps its id, soft-deletes and
writes the class it names."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import Delete, Restore, Save, SaveChanges, before_event
from beanie.platform.access._collection_rules import CollectionRules
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.feature

RAN: list[str] = []


class Crate(Document):
    label: str
    qty: int = Field(default=0, ge=0)

    class Settings:
        name = "nsm_crates"
        use_revision = True
        validate_on_save = True
        use_soft_delete = True

    @before_event(Save)
    def on_save(self) -> None:
        RAN.append("save")

    @before_event(SaveChanges)
    def on_save_changes(self) -> None:
        RAN.append("save_changes")

    @before_event(Delete)
    def on_delete(self) -> None:
        RAN.append("delete")

    @before_event(Restore)
    def on_restore(self) -> None:
        RAN.append("restore")


class Racing(Document):
    n: int = 0

    class Settings:
        name = "nsm_racing"
        use_revision = True

    @before_event(Save)
    async def race(self) -> None:
        await Racing.find({"_id": self.id}).update({"$set": {"n": 99}})


class Beast(Document):
    name: str = ""

    class Settings:
        name = "nsm_beasts"
        is_root = True


class Wolf(Beast):
    howls: bool = False


class Lynx(Beast):
    lives: int = 9


RULES = {
    "nsm_crates": CollectionRules(run_hooks=True),
    "nsm_racing": CollectionRules(run_hooks=True),
    "nsm_beasts": CollectionRules(run_hooks=True),
}
GRANT = ("nsm_crates:view,query,change,delete", "nsm_racing:view,query,change")
BEASTS = "nsm_beasts:view,query,change,delete"


@pytest.fixture
async def shelf() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_no_state") as db:
        await init_on(db, Crate, Racing, Beast, Wolf, Lynx)
        await Crate(label="c", qty=1).insert()
        await Racing(n=1).insert()
        await Wolf(name="grey").insert()
        await Lynx(name="red").insert()
        RAN.clear()
        yield db


def _change(collection: str, filter: dict[str, Any], **values: Any) -> Any:
    return {
        "collection": collection,
        "way": "object",
        "step": "change",
        "filter": filter,
        "set": values,
    }


async def test_the_save_hook_runs_and_the_whole_document_is_written(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shelf, *GRANT, models=[Crate], collections=RULES)
    before = await shelf["nsm_crates"].find_one({"label": "c"})
    assert before is not None
    answer = await box.call(
        "change", _change("nsm_crates", {"label": "c"}, label="d")
    )
    assert answer["ok"] is True
    assert (answer["matched"], answer["affected"]) == (1, 1)
    assert RAN == ["save"]
    row = await shelf["nsm_crates"].find_one({"label": "d"})
    assert row is not None
    assert row["qty"] == 1
    assert row["_revision_id"] != before["_revision_id"]


async def test_the_model_validates_and_the_id_stays(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shelf, *GRANT, models=[Crate], collections=RULES)
    invalid = await box.call(
        "change", _change("nsm_crates", {"label": "c"}, qty=-5)
    )
    assert_refused(invalid, "qty")
    moved = await box.call(
        "change", _change("nsm_crates", {"label": "c"}, _id="x")
    )
    assert_refused(moved, "id")
    row = await shelf["nsm_crates"].find_one({})
    assert row is not None
    assert (row["label"], row["qty"]) == ("c", 1)
    assert RAN == []


async def test_a_stale_revision_is_refused_and_the_row_stays(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shelf, *GRANT, models=[Racing], collections=RULES)
    answer = await box.call("change", _change("nsm_racing", {"n": 1}, n=2))
    assert_refused(answer, "changed after it was read")
    row = await shelf["nsm_racing"].find_one({})
    assert row is not None
    assert row["n"] == 99


async def test_a_soft_delete_and_a_restore_by_object_keep_working(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shelf, *GRANT, models=[Crate], collections=RULES)
    base = {
        "collection": "nsm_crates",
        "way": "object",
        "filter": {"label": "c"},
    }
    gone = await box.call("change", {**base, "step": "delete"})
    assert gone["ok"] is True
    row = await shelf["nsm_crates"].find_one({})
    assert row is not None
    assert row["_deleted_at"] is not None
    back = await box.call("change", {**base, "step": "restore"})
    assert back["ok"] is True
    row = await shelf["nsm_crates"].find_one({})
    assert row is not None
    assert row["_deleted_at"] is None
    assert RAN == ["delete", "restore"]


async def test_a_change_of_a_child_keeps_its_class_and_refuses_a_stranger(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(
        shelf, BEASTS, models=[Beast, Wolf, Lynx], collections=RULES
    )
    done = await box.call(
        "change", _change("nsm_beasts", {"name": "grey"}, howls=True)
    )
    assert done["ok"] is True
    wolf = await shelf["nsm_beasts"].find_one({"name": "grey"})
    assert wolf is not None
    assert (wolf["_class_id"], wolf["howls"]) == ("Beast.Wolf", True)
    refused = await box.call(
        "change", _change("nsm_beasts", {"name": "red"}, howls=False)
    )
    assert_refused(refused, "howls")
    lynx = await shelf["nsm_beasts"].find_one({"name": "red"})
    assert lynx is not None
    assert "howls" not in lynx


async def test_a_targeted_change_keeps_a_stored_key_the_model_does_not_declare(
    shelf: AsyncDatabase[Any],
) -> None:
    await shelf["nsm_crates"].update_one({}, {"$set": {"legacy": "x"}})
    box = LocalAssistant(shelf, *GRANT, models=[Crate], collections=RULES)
    answer = await box.call(
        "change", _change("nsm_crates", {"label": "c"}, label="e")
    )
    assert answer["ok"] is True
    row = await shelf["nsm_crates"].find_one({"label": "e"})
    assert row is not None
    assert row["legacy"] == "x"
