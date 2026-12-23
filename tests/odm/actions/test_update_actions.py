"""The actions of `update()`, `set()` and `inc()` on a document, and which
writes run which actions. The Update actions run, before and after the write,
for their side effects only: exactly what the caller passes is written, what an
action changes in the object is not. `save()` runs the Save actions (not
Update, also with links and back links), `save_changes()` the SaveChanges
actions, a soft delete the Delete actions. `on_conflict` is gone."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import (
    After,
    Before,
    Delete,
    Save,
    SaveChanges,
    SkipActionsOn,
    Update,
    after_event,
    before_event,
)
from beanie.exceptions import UsageError
from beanie.fields import BackLink, Link, WriteRules
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature

SEEN: list[str] = []


class Counter(Document):
    name: str = ""
    n: int = 0
    stamp: int = 0

    class Settings:
        use_state_management = True

    @before_event(Update)
    def before_update(self):
        SEEN.append("before_update")
        self.stamp += 1

    @after_event(Update)
    def after_update(self):
        SEEN.append("after_update")

    @before_event(Save, SaveChanges)
    def before_save(self):
        SEEN.append("before_save")


class Tagged(Document):
    n: int = 0
    tag: str = ""

    class Settings:
        use_revision = True

    @before_event(Update)
    def before_update(self):
        self.tag = "from hook"


class Kid(Document):
    name: str = ""

    @before_event(Update)
    def kid_before_update(self) -> None:
        SEEN.append("kid:pre:U")

    @after_event(Update)
    def kid_after_update(self) -> None:
        SEEN.append("kid:post:U")


class Gate(Document):
    label: str = ""
    house: Link["House"] | None = None

    @before_event(Update)
    def gate_before_update(self) -> None:
        SEEN.append("gate:pre:U")

    @after_event(Update)
    def gate_after_update(self) -> None:
        SEEN.append("gate:post:U")


class House(Document):
    name: str = ""
    kid: Link[Kid] | None = None
    gate: BackLink[Gate] | None = Field(
        default=None, json_schema_extra={"original_field": "house"}
    )

    @before_event(Save)
    def house_before_save(self) -> None:
        SEEN.append("house:pre:S")

    @after_event(Save)
    def house_after_save(self) -> None:
        SEEN.append("house:post:S")

    @before_event(SaveChanges)
    def house_before_save_changes(self) -> None:
        SEEN.append("house:pre:SC")

    @after_event(SaveChanges)
    def house_after_save_changes(self) -> None:
        SEEN.append("house:post:SC")

    @before_event(Update)
    def house_before_update(self) -> None:
        SEEN.append("house:pre:U")

    @after_event(Update)
    def house_after_update(self) -> None:
        SEEN.append("house:post:U")

    class Settings:
        use_state_management = True


class Trashable(Document):
    name: str = "x"

    @before_event(Delete)
    def before_delete(self) -> None:
        SEEN.append("before_delete")

    @after_event(Delete)
    def after_delete(self) -> None:
        SEEN.append("after_delete")

    @before_event(Save, Update)
    def before_save(self) -> None:
        SEEN.append("before_save")

    @after_event(Save, Update)
    def after_save(self) -> None:
        SEEN.append("after_save")

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def ready():
    async with init(Counter, Tagged, Kid, Gate, House, Trashable):
        SEEN.clear()
        yield


async def stored_row(model: type[Document]) -> dict:
    rows = await model.get_pymongo_collection().find().to_list()
    assert len(rows) == 1
    return rows[0]


def update_entries() -> list[str]:
    return [entry for entry in SEEN if entry.endswith(":U")]


async def house_with_links() -> House:
    kid = await Kid(name="kid").insert()
    house = await House(name="a", kid=kid).insert()
    await Gate(label="front", house=house).insert()
    loaded = await House.get(house.id, fetch_links=True)
    assert loaded is not None
    return loaded


# ------------------------------------------------------ Update actions


async def test_the_update_actions_run_before_and_after_the_write(ready):
    counter = await Counter(name="a").insert()
    SEEN.clear()
    await counter.update(Set({Counter.n: 5}))
    assert SEEN == ["before_update", "after_update"]


async def test_what_an_action_changes_in_the_object_is_not_written(ready):
    counter = await Counter(name="a").insert()
    await counter.update(Set({Counter.n: 5}))
    stored = await stored_row(Counter)
    # only the argument was written: the stamp the action put on the object
    # is not in the row
    assert (stored["n"], stored["stamp"]) == (5, 0)
    # the object follows the result of the command
    assert counter.n == 5
    assert counter.stamp == 0


async def test_set_does_not_write_what_the_action_changed(ready):
    tagged = await Tagged().insert()
    await tagged.set({"n": 3})
    stored = await stored_row(Tagged)
    assert (stored["n"], stored["tag"]) == (3, "")


async def test_the_caller_value_is_written_not_the_action_value(ready):
    tagged = await Tagged().insert()
    await tagged.update({"$set": {"tag": "explicit"}})
    assert (await stored_row(Tagged))["tag"] == "explicit"


async def test_set_and_inc_run_the_actions_and_write_only_the_argument(ready):
    counter = await Counter(name="a").insert()
    SEEN.clear()
    await counter.set({Counter.n: 2})
    await counter.inc({Counter.n: 3})
    assert SEEN == ["before_update", "after_update"] * 2
    stored = await stored_row(Counter)
    assert (stored["n"], stored["stamp"]) == (5, 0)


@pytest.mark.parametrize("model", [Counter, Tagged])
async def test_an_aggregation_pipeline_works(ready, model):
    document = await model().insert()
    await document.update([{"$set": {"n": {"$add": ["$n", 4]}}}])
    stored = await stored_row(model)
    assert stored["n"] == 4
    assert document.n == 4
    # the action of Tagged put a tag on the object; it is not written
    if model is Tagged:
        assert stored["tag"] == ""


async def test_skip_actions_still_skips_the_update_actions(ready):
    counter = await Counter().insert()
    SEEN.clear()
    await counter.update(Set({Counter.n: 1}), skip_actions=[Before])
    assert SEEN == ["after_update"]
    SEEN.clear()
    await counter.set({Counter.n: 2}, skip_actions=[After])
    assert SEEN == ["before_update"]
    SEEN.clear()
    await counter.inc({Counter.n: 1}, skip_actions_on=SkipActionsOn.OWNER)
    assert SEEN == []


async def test_save_and_save_changes_run_no_update_action(ready):
    counter = Counter(name="a")
    await counter.save()
    assert SEEN == ["before_save"]
    SEEN.clear()
    counter.name = "b"
    await counter.save_changes()
    assert SEEN == ["before_save"]
    assert (await stored_row(Counter))["name"] == "b"


async def test_update_takes_no_on_conflict(ready):
    counter = await Counter().insert()
    with pytest.raises(UsageError, match="on_conflict"):
        await counter.update(Set({Counter.n: 1}), on_conflict="RAISE")
    with pytest.raises(UsageError, match="on_conflict"):
        await counter.set({Counter.n: 1}, on_conflict="RAISE")


# ----------------------------------------- save and the Update actions


@pytest.mark.parametrize(
    "link_rule", [WriteRules.DO_NOTHING, WriteRules.WRITE]
)
async def test_save_runs_no_update_hook(ready, link_rule):
    house = await house_with_links()
    SEEN.clear()
    house.name = "changed"
    await house.save(link_rule=link_rule)
    assert update_entries() == []
    assert "house:pre:S" in SEEN
    assert "house:post:S" in SEEN


async def test_save_of_a_new_document_runs_no_update_hook(ready):
    kid = await Kid(name="kid").insert()
    SEEN.clear()
    await House(name="new", kid=kid).save()
    assert update_entries() == []
    assert "house:pre:S" in SEEN


async def test_save_changes_runs_its_own_hooks_and_no_update_hook(ready):
    house = await house_with_links()
    SEEN.clear()
    house.name = "changed"
    await house.save_changes()
    assert update_entries() == []
    assert "house:pre:SC" in SEEN
    assert "house:post:SC" in SEEN


async def test_set_and_update_run_the_update_hooks_of_the_document_only(ready):
    house = await house_with_links()
    SEEN.clear()
    await house.set({House.name: "set"})
    assert SEEN == ["house:pre:U", "house:post:U"]
    SEEN.clear()
    await house.update({"$set": {"name": "updated"}})
    assert SEEN == ["house:pre:U", "house:post:U"]


# ---------------------------------------------------------- soft delete


async def test_a_soft_delete_fires_the_delete_actions_and_no_save_actions(
    ready,
):
    document = await Trashable().insert()
    SEEN.clear()
    await document.delete()
    assert SEEN == ["before_delete", "after_delete"]
    assert document.is_deleted()
    assert await Trashable.get(document.id) is None


async def test_skip_actions_works_on_a_soft_delete(ready):
    document = await Trashable().insert()
    SEEN.clear()
    await document.delete(skip_actions=[Before])
    assert SEEN == ["after_delete"]
    other = await Trashable().insert()
    SEEN.clear()
    await other.delete(skip_actions=[After, "before_delete"])
    assert SEEN == []


async def test_a_hard_delete_of_a_soft_class_fires_the_delete_actions_once(
    ready,
):
    document = await Trashable().insert()
    SEEN.clear()
    await document.delete(hard=True)
    assert SEEN == ["before_delete", "after_delete"]
