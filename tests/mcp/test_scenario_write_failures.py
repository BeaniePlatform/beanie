"""Scenarios of a write by object that goes wrong: a concurrent writer, a failing hook, a drifted row."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from bson import ObjectId
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.actions import SaveChanges, before_event
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.access._journal import journal_collection
from beanie.platform.mcp import McpConfig
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, connected, serving

pytestmark = pytest.mark.scenario

WRITER = AccessRole(
    name="writer",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights={
        Right.READ,
        Right.QUERY,
        Right.CREATE,
        Right.EDIT,
        Right.DELETE,
    },
)

Race = Callable[[], Awaitable[None]]
RACES: list[Race] = []
"""The write another client makes while a save of `Order` is under way."""


class Order(Document):
    total: int = 0

    class Settings:
        name = "orders"
        use_revision = True
        use_state_management = True

    @before_event(SaveChanges)
    async def let_the_other_writer_in(self) -> None:
        while RACES:
            await RACES.pop()()


class Failing(Document):
    label: str = ""

    class Settings:
        name = "mcw_failing"
        use_state_management = True

    @before_event(SaveChanges)
    def close_for_stocktaking(self) -> None:
        raise ValueError("closed for stocktaking")


class BatchDoc(Document):
    name: str = ""
    tag: str = ""

    class Settings:
        use_state_management = True

    @before_event(SaveChanges)
    def refuse_b(self) -> None:
        if self.name == "b":
            raise ValueError("secret-reason")


class Counter(Document):
    value: int = 0

    class Settings:
        use_state_management = True
        validate_on_save = False


@asynccontextmanager
async def _client(
    db: AsyncDatabase[Any],
    models: list[type[Document]],
    audit: MemoryAudit,
) -> AsyncIterator[Any]:
    """An MCP client of a server-mode instance that runs the hooks of every model."""
    rules = {
        model.beanie_model.settings.name: CollectionRules(run_hooks=True)
        for model in models
        if model.beanie_model.settings.name is not None
    }
    config = McpConfig(mode=Mode.FULL, run=RunMode.SERVER, collections=rules)
    async with serving(db, config, audit, models=models) as (url, accounts):
        await accounts.create_role(WRITER)
        await accounts.create_user("ann", [WRITER.name])
        secret, _ = await accounts.create_token(
            "ann", "laptop", mode=Mode.FULL
        )
        async with connected(url, secret) as client:
            yield client


async def _call(
    client: Any, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    answer: dict[str, Any] = json.loads(result.content[0].text)
    return answer


def _change(
    collection: str, filter: dict[str, Any], **values: Any
) -> dict[str, Any]:
    return {
        "way": "object",
        "step": "change",
        "collection": collection,
        "filter": filter,
        "set": values,
    }


async def _journal(db: AsyncDatabase[Any], collection: str) -> list[Any]:
    return [
        row
        async for row in db[journal_collection(SERVICE_COLLECTION)]
        .find({"security": False, "collection": collection})
        .sort("at", 1)
    ]


async def test_mcp_55_a_row_changed_by_another_writer_is_not_clobbered() -> (
    None
):
    async with scratch_database("mcp_race") as db:
        await init_on(db, Order, skip_indexes=True)
        audit = MemoryAudit()
        async with _client(db, [Order], audit) as client:
            # case A: another client changes the row between the load and the save
            first = await Order(total=1).insert()

            async def other_writer_changes() -> None:
                other = await Order.get(first.id)
                assert other is not None
                other.total = 50
                await other.save()

            RACES.append(other_writer_changes)
            changed = await _call(
                client,
                "change",
                _change("orders", {"_id": str(first.id)}, total=2),
            )
            assert changed == {
                "ok": False,
                "error": "a document of 'Order' changed after it was read, "
                "so it was not written",
                "hint": "Read the document again and repeat the change.",
            }
            stored = await db["orders"].find_one({"_id": first.id})
            assert stored is not None
            assert stored["total"] == 50

            # case B: another client deletes the row in the same moment
            second = await Order(total=1).insert()

            async def other_writer_deletes() -> None:
                other = await Order.get(second.id)
                assert other is not None
                await other.delete()

            RACES.append(other_writer_deletes)
            gone = await _call(
                client,
                "change",
                _change("orders", {"_id": str(second.id)}, total=2),
            )
            assert gone == {
                "ok": False,
                "error": "a document of 'Order' was deleted or changed after "
                "it was read, so it was not written",
                "hint": "Read the document again and repeat the change.",
            }
            assert await db["orders"].find_one({"_id": second.id}) is None

            entries = await _journal(db, "orders")
            assert [
                (e["action"], e["status"], e["error"]) for e in entries
            ] == [
                ("change", "failed", "RevisionChangedError"),
                ("change", "failed", "RevisionChangedError"),
            ]
            assert [e["affected"] for e in entries] == [0, 0]
        failed = [event for event in audit.events if event.ok is False]
        assert [e.operation for e in failed] == ["change", "change"]
        assert not any(
            "internal error" in (event.error or "") for event in failed
        )


async def test_mcp_56_a_failing_hook_is_named_by_kind_only_and_nothing_is_written() -> (
    None
):
    async with scratch_database("mcp_hook_fail") as db:
        await init_on(db, Failing, skip_indexes=True)
        await db["mcw_failing"].insert_one({"label": "f"})
        audit = MemoryAudit()
        async with _client(db, [Failing], audit) as client:
            answer = await _call(
                client,
                "change",
                _change("mcw_failing", {"label": "f"}, label="g"),
            )
        assert answer["ok"] is False
        assert answer["error"] == (
            "a hook of 'Failing' stopped the write (ValueError)"
        )
        assert answer["hint"].startswith(
            "The hook is code of the application and its message is not shown"
        )
        stored = await db["mcw_failing"].find_one({})
        assert stored is not None
        assert stored["label"] == "f"
        everything = str(answer) + str(await _journal(db, "mcw_failing"))
        everything += str([event.to_dict() for event in audit.events])
        assert "closed for stocktaking" not in everything


async def test_mcp_57_a_batch_stops_at_the_failing_hook_and_the_journal_keeps_the_progress() -> (
    None
):
    async with scratch_database("mcp_hook_batch") as db:
        await init_on(db, BatchDoc, skip_indexes=True)
        first = await BatchDoc(name="a", tag="go").insert()
        second = await BatchDoc(name="b", tag="go").insert()
        audit = MemoryAudit()
        async with _client(db, [BatchDoc], audit) as client:
            answer = await _call(
                client,
                "change",
                {
                    **_change("BatchDoc", {"tag": "go"}, tag="done"),
                    "many": True,
                },
            )
        assert answer["ok"] is False
        assert answer["error"] == (
            "a hook of 'BatchDoc' stopped the write (ValueError)"
        )
        tags = {
            row["name"]: row["tag"] async for row in db["BatchDoc"].find({})
        }
        assert tags == {"a": "done", "b": "go"}
        [entry] = await _journal(db, "BatchDoc")
        assert entry["status"] == "failed"
        assert entry["error"] == "HookError"
        assert entry["affected"] == 1
        assert entry["doc_ids"] == [first.id]
        assert second.id not in entry["doc_ids"]
        everything = str(answer) + str(entry)
        everything += str([event.to_dict() for event in audit.events])
        assert "secret-reason" not in everything


async def test_mcp_58_a_row_that_drifted_from_its_model_is_read_raw_refused_by_object_and_repaired_by_query() -> (
    None
):
    async with scratch_database("mcp_drift") as db:
        await init_on(db, Counter, skip_indexes=True)
        drifted = await db["Counter"].insert_one({"value": "not-an-int"})
        ident = str(drifted.inserted_id)
        box = LocalAssistant(
            db, "*:view,query,add,change,delete", models=[Counter]
        )
        seen = await box.call(
            "query", {"collection": "Counter", "pipeline": []}
        )
        assert seen["ok"] is True
        assert seen["documents"] == [{"_id": ident, "value": "not-an-int"}]

        refused = await box.call(
            "change", _change("Counter", {"_id": ident}, value=5)
        )
        assert refused["ok"] is False
        assert (
            "does not fit the model: value (int_parsing)" in refused["error"]
        )
        assert "internal error" not in refused["error"]
        assert "write by query" in refused["hint"]
        untouched = await db["Counter"].find_one({"_id": ObjectId(ident)})
        assert untouched is not None
        assert untouched["value"] == "not-an-int"

        repaired = await box.call(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": "Counter",
                "filter": {"_id": ident},
                "update": {"$set": {"value": 5}},
            },
        )
        assert repaired["ok"] is True, repaired
        assert repaired["affected"] == 1
        again = await box.call(
            "change", _change("Counter", {"_id": ident}, value=6)
        )
        assert again["ok"] is True, again
        final = await db["Counter"].find_one({"_id": ObjectId(ident)})
        assert final is not None
        assert final["value"] == 6
