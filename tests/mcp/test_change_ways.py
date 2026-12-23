"""The `change` tool writes in two ways, by query and by object.

The grammar is `way` and `step`. The words of the tool (the instructions of
the server, the description and the schema of `change`, the topic `writes` of
`describe`) all come from one table, so each step of the table is in each of
them. A collection writes by object only when `run_hooks` is on for it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Way
from beanie.actions import Insert, Save, SaveChanges, before_event
from beanie.exceptions import AccessError
from beanie.platform.access._collection_rules import (
    CollectionRules,
    read_collection_tables,
)
from beanie.platform.mcp._server import INSTRUCTIONS
from beanie.platform.mcp._vocabulary import (
    TOPICS,
    WRITE_STEPS,
    change_description,
)
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.feature

RAN: list[str] = []


class Parcel(Document):
    """A parcel on a shelf."""

    label: str
    qty: int = 0

    class Settings:
        name = "mcw_parcels"
        use_revision = True
        use_state_management = True
        use_soft_delete = True

    @before_event(Insert)
    def on_insert(self) -> None:
        RAN.append("insert")

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("change")


class Crate(Document):
    label: str

    class Settings:
        name = "mcw_crates"
        use_state_management = True

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("crate")


GRANT = "mcw_parcels:view,query,add,change,delete"
HOOKS = {"mcw_parcels": CollectionRules(run_hooks=True)}


@pytest.fixture
async def shelf() -> AsyncIterator[AsyncDatabase[Any]]:
    RAN.clear()
    async with scratch_database("mcp_ways") as db:
        await init_on(db, Parcel, Crate)
        await Parcel(label="one").insert()
        await Crate(label="c").insert()
        RAN.clear()
        yield db


def _tool(box: LocalAssistant, name: str) -> Any:
    (found,) = [t for t in box.box.tools() if t.name == name]
    return found


async def test_the_schema_has_way_and_step_and_no_operation(
    shelf: AsyncDatabase[Any],
) -> None:
    assert await shelf["mcw_parcels"].count_documents({}) == 1
    box = LocalAssistant(shelf, GRANT, models=[Parcel])
    schema = _tool(box, "change").schema
    assert "operation" not in schema["properties"]
    assert schema["required"] == ["way", "step", "collection"]
    assert schema["properties"]["way"]["enum"] == ["query", "object"]
    assert schema["properties"]["step"]["enum"] == [
        "update",
        "delete",
        "restore",
        "insert",
        "change",
    ]
    assert "set" in schema["properties"]


async def test_every_step_of_the_table_is_in_every_text_of_the_tool(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shelf, GRANT, models=[Parcel], collections=HOOKS)
    description = _tool(box, "change").description
    page = await box.call("describe", {"topic": "writes"})
    assert page["ok"] is True
    listed = {(row["way"], row["step"]) for row in page["steps"]}
    assert listed == {(s.way.value, s.name) for s in WRITE_STEPS}
    for step in WRITE_STEPS:
        for text in (INSTRUCTIONS, description):
            assert step.way.value in text
            assert step.name in text
        assert step.does in description
    for topic in TOPICS:
        assert topic.name in INSTRUCTIONS
        assert topic.name in _tool(box, "describe").description
    assert _tool(box, "describe").schema["properties"]["topic"]["enum"] == [
        topic.name for topic in TOPICS
    ]


async def test_a_grant_without_delete_offers_no_delete_or_restore(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(
        shelf, "mcw_parcels:view,query,add,change", models=[Parcel]
    )
    schema = _tool(box, "change").schema
    assert schema["properties"]["step"]["enum"] == [
        "update",
        "insert",
        "change",
    ]
    page = await box.call("describe", {"topic": "writes"})
    assert {row["step"] for row in page["steps"]} == {
        "update",
        "insert",
        "change",
    }


async def test_a_step_outside_the_way_is_refused_with_the_steps_of_the_way(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shelf, GRANT, models=[Parcel], collections=HOOKS)
    answer = await box.call(
        "change",
        {"collection": "mcw_parcels", "way": "query", "step": "insert"},
    )
    assert_refused(answer, "insert")
    assert "update, delete, restore" in answer["hint"]
    odd = await box.call(
        "change",
        {"collection": "mcw_parcels", "way": "bulk", "step": "update"},
    )
    assert_refused(odd, "bulk")
    assert "query, object" in odd["hint"]
    missing = await box.call(
        "change", {"collection": "mcw_parcels", "step": "update"}
    )
    assert_refused(missing, "way")


async def test_the_hook_runs_by_object_and_not_by_query(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shelf, GRANT, models=[Parcel], collections=HOOKS)
    base = {"collection": "mcw_parcels", "filter": {"label": "one"}}
    by_query = await box.call(
        "change",
        {
            **base,
            "way": "query",
            "step": "update",
            "update": {"$set": {"qty": 1}},
        },
    )
    assert by_query["ok"] is True
    assert by_query["way"] == "query"
    assert RAN == []
    by_object = await box.call(
        "change",
        {**base, "way": "object", "step": "change", "set": {"qty": 2}},
    )
    assert by_object["ok"] is True
    assert by_object["way"] == "object"
    assert (by_object["matched"], by_object["affected"]) == (1, 1)
    assert RAN == ["change"]
    row = await shelf["mcw_parcels"].find_one({"label": "one"})
    assert row is not None
    assert row["qty"] == 2


async def test_insert_runs_its_hook_only_where_run_hooks_is_on(
    shelf: AsyncDatabase[Any],
) -> None:
    on = LocalAssistant(shelf, GRANT, models=[Parcel], collections=HOOKS)
    request = {
        "collection": "mcw_parcels",
        "way": "object",
        "step": "insert",
        "documents": [{"label": "two"}],
    }
    assert (await on.call("change", request))["ok"] is True
    assert RAN == ["insert"]
    off = LocalAssistant(shelf, GRANT, models=[Parcel])
    RAN.clear()
    assert (await off.call("change", request))["ok"] is True
    assert RAN == []


async def test_a_collection_with_run_hooks_off_writes_by_object_without_hooks(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(
        shelf,
        GRANT,
        "mcw_crates:view,query,add,change,delete",
        models=[Parcel, Crate],
        collections=HOOKS,
    )
    answer = await box.call(
        "change",
        {
            "collection": "mcw_crates",
            "way": "object",
            "step": "change",
            "filter": {"label": "c"},
            "set": {"label": "d"},
        },
    )
    assert answer["ok"] is True
    assert any("hooks did not run" in note for note in answer["notes"])
    assert RAN == []
    row = await shelf["mcw_crates"].find_one({})
    assert row is not None
    assert row["label"] == "d"


async def test_a_refused_field_is_shown_with_its_name_and_not_its_value(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shelf, GRANT, models=[Parcel], collections=HOOKS)
    answer = await box.call(
        "change",
        {
            "collection": "mcw_parcels",
            "way": "object",
            "step": "change",
            "filter": {"label": "one"},
            "set": {"colour": "secret-red"},
        },
    )
    assert_refused(answer, "colour")
    assert "secret-red" not in answer["error"] + answer["hint"]


async def test_a_hook_that_fails_is_shown_with_a_hint(
    shelf: AsyncDatabase[Any],
) -> None:
    class Failing(Document):
        label: str

        class Settings:
            name = "mcw_failing"
            use_state_management = True

        @before_event(SaveChanges)
        def refuse(self) -> None:
            raise ValueError("closed for stocktaking")

    await init_on(shelf, Failing)
    await Failing(label="f").insert()
    box = LocalAssistant(
        shelf,
        "mcw_failing:view,query,add,change",
        models=[Failing],
        collections={"mcw_failing": CollectionRules(run_hooks=True)},
    )
    answer = await box.call(
        "change",
        {
            "collection": "mcw_failing",
            "way": "object",
            "step": "change",
            "filter": {"label": "f"},
            "set": {"label": "g"},
        },
    )
    assert_refused(answer, "ValueError")
    assert "closed for stocktaking" not in answer["error"] + answer["hint"]
    assert answer["hint"]


async def test_the_writes_page_says_the_object_way_is_open_without_hooks(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(
        shelf, GRANT, models=[Parcel, Crate], collections=HOOKS
    )
    page = await box.call("describe", {"topic": "writes"})
    text = str(page)
    assert "open only" not in text
    assert "hooks are skipped" in text


async def test_the_writes_page_names_no_collection_the_caller_may_not_open(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(
        shelf,
        GRANT,
        models=[Parcel, Crate],
        collections={
            "mcw_parcels": CollectionRules(run_hooks=True),
            "mcw_crates": CollectionRules(run_hooks=True),
        },
    )
    page = await box.call("describe", {"topic": "writes"})
    assert page["ok"] is True
    assert page["run_hooks"] == ["mcw_parcels"]
    assert "mcw_crates" not in str(page)


async def test_describe_models_shows_run_hooks_and_the_write_settings(
    shelf: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(
        shelf,
        GRANT,
        "mcw_crates:view,query",
        models=[Parcel, Crate],
        collections=HOOKS,
    )
    page = await box.call("describe", {"topic": "models"})
    by_name = {row["model"]: row for row in page["models"]}
    assert by_name["Parcel"]["run_hooks"] is True
    assert by_name["Crate"]["run_hooks"] is False
    assert by_name["Parcel"]["state_management"] is True
    assert by_name["Parcel"]["validates"] is False


def test_the_toml_key_run_hooks_is_read_and_must_be_true_or_false() -> None:
    found = read_collection_tables({"orders": {"run_hooks": True}})
    assert found["orders"].run_hooks is True
    assert read_collection_tables({"orders": {}})["orders"].run_hooks is False
    with pytest.raises(AccessError, match="run_hooks") as refused:
        read_collection_tables({"orders": {"run_hooks": "yes"}})
    assert refused.value.beanie_hint


async def test_a_value_the_model_refuses_by_object_is_shown_with_its_field(
    shelf: AsyncDatabase[Any],
) -> None:
    class Strict(Document):
        qty: int = 0

        class Settings:
            name = "mcw_strict"
            use_state_management = True
            validate_on_save = True

    await init_on(shelf, Strict)
    await Strict(qty=1).insert()
    box = LocalAssistant(
        shelf,
        "mcw_strict:view,query,change",
        models=[Strict],
        collections={"mcw_strict": CollectionRules(run_hooks=True)},
    )
    answer = await box.call(
        "change",
        {
            "collection": "mcw_strict",
            "way": "object",
            "step": "change",
            "filter": {"qty": 1},
            "set": {"qty": "heavy-secret"},
        },
    )
    assert_refused(answer, "qty")
    assert "heavy-secret" not in answer["error"] + answer["hint"]


async def test_describe_models_says_a_model_validates_on_assignment(
    shelf: AsyncDatabase[Any],
) -> None:
    class Assigned(Document):
        model_config = {"validate_assignment": True}
        qty: int = 0

        class Settings:
            name = "mcw_assigned"

    await init_on(shelf, Assigned)
    await Assigned(qty=1).insert()
    box = LocalAssistant(
        shelf,
        "mcw_assigned:view,query",
        "mcw_crates:view,query",
        models=[Assigned, Crate],
    )
    page = await box.call("describe", {"topic": "models"})
    by_name = {row["model"]: row for row in page["models"]}
    assert by_name["Assigned"]["validates"] is True
    assert by_name["Crate"]["validates"] is False


def test_the_description_names_only_the_ways_of_the_steps_it_is_given() -> (
    None
):
    query_only = tuple(s for s in WRITE_STEPS if s.way is Way.QUERY)
    text = change_description(query_only)
    assert "Way 'query'" in text
    assert "Way 'object'" not in text
    assert "'insert'" not in text
    assert "'update' (" in text


async def test_a_model_without_state_management_is_changed_by_object(
    shelf: AsyncDatabase[Any],
) -> None:
    class Bare(Document):
        label: str
        qty: int = 0

        class Settings:
            name = "mcw_bare"
            use_revision = True

        @before_event(Save)
        def note(self) -> None:
            RAN.append("save")

    await init_on(shelf, Bare)
    await Bare(label="b", qty=5).insert()
    RAN.clear()
    box = LocalAssistant(
        shelf,
        "mcw_bare:view,query,change",
        models=[Bare],
        collections={"mcw_bare": CollectionRules(run_hooks=True)},
    )
    answer = await box.call(
        "change",
        {
            "collection": "mcw_bare",
            "way": "object",
            "step": "change",
            "filter": {"label": "b"},
            "set": {"label": "c"},
        },
    )
    assert answer["ok"] is True
    assert (answer["matched"], answer["affected"]) == (1, 1)
    assert RAN == ["save"]
    row = await shelf["mcw_bare"].find_one({})
    assert row is not None
    assert (row["label"], row["qty"]) == ("c", 5)


async def test_a_field_cannot_be_removed_by_object_but_can_by_query(
    shelf: AsyncDatabase[Any],
) -> None:
    await Parcel(label="u", qty=4).insert()
    box = LocalAssistant(shelf, GRANT, models=[Parcel], collections=HOOKS)
    base = {"collection": "mcw_parcels", "filter": {"label": "u"}}
    answer = await box.call(
        "change",
        {
            **base,
            "way": "object",
            "step": "change",
            "update": {"$unset": {"qty": ""}},
        },
    )
    assert_refused(answer, "qty: a field cannot be removed here")
    assert "clear its value instead" in answer["error"]
    assert '"query"' in answer["hint"]
    assert "$unset" in answer["hint"]
    row = await shelf["mcw_parcels"].find_one({"label": "u"})
    assert row is not None
    assert row["qty"] == 4
    removed = await box.call(
        "change",
        {
            **base,
            "way": "query",
            "step": "update",
            "update": {"$unset": {"qty": ""}},
        },
    )
    assert removed["ok"] is True
    row = await shelf["mcw_parcels"].find_one({"label": "u"})
    assert row is not None
    assert "qty" not in row
