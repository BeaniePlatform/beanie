"""Feature tests for `MigrationNode.run_migration_class` and migration walks."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pymongo import ASCENDING
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import MigrationError
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import free_fall_migration
from beanie.migrations._controllers._base import BaseMigrationController
from beanie.migrations._database import MigrationContext
from beanie.migrations._models import (
    MigrationLog,
    RunningDirections,
    RunningMode,
)
from beanie.migrations._runner import MigrationNode
from tests.support.database import (
    init_on,
    require_replica_set,
    scratch_database,
    server_dsn,
)

pytestmark = pytest.mark.feature


class Entry(Document):
    label: str = ""

    class Settings:
        name = "runner_entries"


class IndexedEntry(Document):
    sequence: int = 0

    class Settings:
        name = "runner_indexed_entries"
        indexes = [[("sequence", ASCENDING)]]


class MigrationBoomError(Exception):
    pass


FORWARD = RunningMode(direction=RunningDirections.FORWARD, distance=0)
BACKWARD = RunningMode(direction=RunningDirections.BACKWARD, distance=0)


@pytest.fixture
async def context() -> AsyncIterator[MigrationContext]:
    async with scratch_database("runner_exec") as database:
        await init_on(database, MigrationLog)
        yield MigrationContext(client=database.client, database=database)


def _node(
    context: MigrationContext, name: str, **kwargs: Any
) -> MigrationNode:
    return MigrationNode(name, context, **kwargs)


def _step(
    calls: list[tuple[str, Any]],
    name: str,
    models: tuple[type[Document], ...] = (Entry,),
) -> BaseMigrationController:
    @free_fall_migration(document_models=list(models))
    async def function(self: Any, session: Any) -> None:
        await asyncio.sleep(0)
        calls.append((name, session))

    return function


async def _current_names(database: AsyncDatabase[Any]) -> list[str]:
    rows = database["migrations_log"].find({"is_current": True}).sort("_id")
    return [row["name"] async for row in rows]


async def _all_names(database: AsyncDatabase[Any]) -> list[tuple[str, bool]]:
    rows = database["migrations_log"].find({}).sort("_id")
    return [(row["name"], row["is_current"]) async for row in rows]


async def _run(
    context: MigrationContext,
    cls: type | None,
    node: MigrationNode | None = None,
    *,
    log_as: MigrationNode | None = None,
    transaction: bool = False,
    dropping: bool = False,
) -> None:
    target = node or _node(context, "node")
    await target.run_migration_class(
        cls,
        allow_index_dropping=dropping,
        use_transaction=transaction,
        log_as=log_as,
    )


def _failing_class(calls: list[str]) -> type:
    class Forward:
        @free_fall_migration(document_models=[Entry])
        async def first(self, session: Any) -> None:
            await Entry(label="written").insert(session=session)
            calls.append("first")

        @free_fall_migration(document_models=[Entry])
        async def second(self, session: Any) -> None:
            await asyncio.sleep(0)
            raise MigrationBoomError("failed")

    return Forward


def _chain(
    context: MigrationContext,
    forward_calls: list[tuple[str, Any]],
    backward_calls: list[tuple[str, Any]],
    backward_missing: tuple[str, ...] = (),
) -> tuple[MigrationNode, list[MigrationNode]]:
    root = _node(context, "root")
    previous = root
    nodes: list[MigrationNode] = []
    for index in range(1, 4):
        name = f"00{index}.py"

        class Forward:
            go = _step(forward_calls, f"f{index}", models=(Entry,))

        class Backward:
            go = _step(backward_calls, f"b{index}", models=(Entry,))

        node = _node(
            context,
            name,
            forward_class=Forward,
            backward_class=None if name in backward_missing else Backward,
            prev_migration=previous,
        )
        previous.next_migration = node
        previous = node
        nodes.append(node)
    return root, nodes


async def _run_back(node: MigrationNode, distance: int) -> None:
    mode = RunningMode(direction=RunningDirections.BACKWARD, distance=distance)
    await node.run(mode, allow_index_dropping=False, use_transaction=False)


# ------------------------------------------------------------- what runs


async def test_functions_run_in_the_order_they_are_written(
    context: MigrationContext,
) -> None:
    calls: list[tuple[str, Any]] = []

    class Forward:
        zeta = _step(calls, "zeta")
        alpha = _step(calls, "alpha")
        mid = _step(calls, "mid")

    await _run(context, Forward, transaction=False)
    assert [name for name, _ in calls] == ["zeta", "alpha", "mid"]


async def test_functions_in_a_migration_file_run_in_written_order(
    tmp_path: Path,
) -> None:
    script = """
from beanie import Document
from beanie.migrations import free_fall_migration


class OrderStep(Document):
    name: str

    class Settings:
        name = "order_steps"


class Forward:
    @free_fall_migration(document_models=[OrderStep])
    async def zebra(self, session):
        await OrderStep(name="zebra").insert(session=session)

    @free_fall_migration(document_models=[OrderStep])
    async def apple(self, session):
        await OrderStep(name="apple").insert(session=session)

    @free_fall_migration(document_models=[OrderStep])
    async def mango(self, session):
        await OrderStep(name="mango").insert(session=session)
"""
    (tmp_path / "20240101000000_order.py").write_text(script, encoding="utf-8")
    async with scratch_database("runner_order") as database:
        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=database.name,
                out=str(tmp_path),
                use_transaction=False,
            )
        )
        rows = [
            row["name"]
            async for row in database["order_steps"].find({}).sort("_id")
        ]
        assert rows == ["zebra", "apple", "mango"]


async def test_base_class_functions_come_first_and_override_counts_once(
    context: MigrationContext,
) -> None:
    calls: list[tuple[str, Any]] = []

    class Base:
        first = _step(calls, "base first")
        shared = _step(calls, "base shared")
        last = _step(calls, "base last")

    class Forward(Base):
        own = _step(calls, "own")
        shared = _step(calls, "sub shared")

    await _run(context, Forward, transaction=False)
    assert [name for name, _ in calls] == [
        "base first",
        "sub shared",
        "base last",
        "own",
    ]


async def test_other_attributes_of_the_class_are_ignored(
    context: MigrationContext,
) -> None:
    calls: list[tuple[str, Any]] = []

    class Forward:
        number = 5
        text = "x"

        def helper(self) -> None:
            calls.append(("helper", None))

        run_me = _step(calls, "run_me")

    await _run(context, Forward, transaction=False)
    assert [entry[0] for entry in calls] == ["run_me"]


async def test_each_function_finishes_before_the_next_starts(
    context: MigrationContext,
) -> None:
    log: list[str] = []

    class Forward:
        @free_fall_migration(document_models=[Entry])
        async def slow(self, session: Any) -> None:
            log.append("slow start")
            await asyncio.sleep(0.05)
            log.append("slow end")

        @free_fall_migration(document_models=[Entry])
        async def quick(self, session: Any) -> None:
            await asyncio.sleep(0)
            log.append("quick")

    await _run(context, Forward, transaction=False)
    assert log == ["slow start", "slow end", "quick"]


async def test_none_or_empty_class_runs_nothing_and_still_logs(
    context: MigrationContext,
) -> None:
    target_node = _node(context, "keeps_log")
    await _run(context, None, log_as=target_node, transaction=False)
    assert await _current_names(context.database) == ["keeps_log"]

    class Empty:
        pass

    await _run(context, Empty, log_as=target_node, transaction=False)
    assert await _all_names(context.database) == [
        ("keeps_log", False),
        ("keeps_log", True),
    ]


async def test_models_of_the_function_are_registered_before_it_runs(
    context: MigrationContext,
) -> None:
    seen: list[int] = []

    class Forward:
        @free_fall_migration(document_models=[Entry])
        async def use_entry(self, session: Any) -> None:
            await Entry(label="made").insert(session=session)
            seen.append(await Entry.find_all(session=session).count())

    await _run(context, Forward, transaction=False)
    assert seen == [1]


async def test_allow_index_dropping_is_passed_to_the_registration(
    context: MigrationContext,
) -> None:
    await init_on(context.database, IndexedEntry)
    await context.database["runner_indexed_entries"].create_index(
        [("stray", ASCENDING)], name="stray_1"
    )

    class Forward:
        @free_fall_migration(document_models=[IndexedEntry])
        async def touch(self, session: Any) -> None:
            await asyncio.sleep(0)

    await _run(context, Forward, transaction=False, dropping=False)
    assert (
        "stray_1"
        in await context.database["runner_indexed_entries"].index_information()
    )
    await _run(context, Forward, transaction=False, dropping=True)
    assert (
        "stray_1"
        not in await context.database[
            "runner_indexed_entries"
        ].index_information()
    )


# --------------------------------------------------- session, transaction


@pytest.mark.replica_set
async def test_every_function_gets_one_session_and_it_is_closed_after(
    context: MigrationContext,
) -> None:
    await require_replica_set(context.client)
    calls: list[tuple[str, Any]] = []

    class Forward:
        one = _step(calls, "one")
        two = _step(calls, "two")

    await _run(context, Forward, transaction=True)
    sessions = [session for _, session in calls]
    assert sessions[0] is sessions[1]
    assert sessions[0] is not None
    assert sessions[0].has_ended


@pytest.mark.replica_set
async def test_transaction_is_open_while_the_functions_run(
    context: MigrationContext,
) -> None:
    await require_replica_set(context.client)
    states: list[bool] = []

    class Forward:
        @free_fall_migration(document_models=[Entry])
        async def look(self, session: Any) -> None:
            await asyncio.sleep(0)
            states.append(session.in_transaction)

    await _run(context, Forward, transaction=True)
    await _run(context, Forward, transaction=False)
    assert states == [True, False]


@pytest.mark.replica_set
async def test_failure_with_transaction_rolls_back_data_and_log(
    context: MigrationContext,
) -> None:
    await require_replica_set(context.client)
    calls: list[str] = []
    with pytest.raises(MigrationBoomError, match="failed"):
        await _run(
            context,
            _failing_class(calls),
            log_as=_node(context, "n"),
            transaction=True,
        )
    assert calls == ["first"]
    assert await context.database["runner_entries"].count_documents({}) == 0
    assert await _all_names(context.database) == []


async def test_failure_without_transaction_keeps_data_but_no_log(
    context: MigrationContext,
) -> None:
    calls: list[str] = []
    with pytest.raises(MigrationBoomError, match="failed"):
        await _run(
            context,
            _failing_class(calls),
            log_as=_node(context, "n"),
            transaction=False,
        )
    assert calls == ["first"]
    assert await context.database["runner_entries"].count_documents({}) == 1
    assert await _all_names(context.database) == []


# ------------------------------------------------------------------ the log


async def test_log_entry_is_added_and_old_current_entries_are_cleared(
    context: MigrationContext,
) -> None:
    first, second = _node(context, "one.py"), _node(context, "two.py")
    await _run(context, None, log_as=first, transaction=False)
    await _run(context, None, log_as=second, transaction=False)
    assert await _all_names(context.database) == [
        ("one.py", False),
        ("two.py", True),
    ]


async def test_log_as_none_clears_every_current_entry(
    context: MigrationContext,
) -> None:
    await _run(
        context, None, log_as=_node(context, "one.py"), transaction=False
    )
    await _run(context, None, log_as=None, transaction=False)
    assert await _current_names(context.database) == []
    assert await _all_names(context.database) == [("one.py", False)]


async def test_log_is_written_after_the_functions_have_finished(
    context: MigrationContext,
) -> None:
    seen: list[int] = []

    class Forward:
        @free_fall_migration(document_models=[Entry])
        async def look(self, session: Any) -> None:
            seen.append(
                await context.database["migrations_log"].count_documents({})
            )

    await _run(context, Forward, log_as=_node(context, "n"), transaction=False)
    assert seen == [0]
    assert await _current_names(context.database) == ["n"]


# ----------------------------------------------------- backward and the walk


async def test_forward_walk_logs_the_last_node(
    context: MigrationContext,
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, _ = _chain(context, forward, backward)
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    assert [name for name, _ in forward] == ["f1", "f2", "f3"]
    assert await _current_names(context.database) == ["003.py"]


async def test_full_backward_run_ends_with_root_current(
    context: MigrationContext,
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, nodes = _chain(context, forward, backward)
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    await nodes[-1].run(
        BACKWARD, allow_index_dropping=False, use_transaction=False
    )
    assert [name for name, _ in backward] == ["b3", "b2", "b1"]
    assert await _current_names(context.database) == ["root"]


async def test_backward_with_distance_that_stops_at_the_start_ends_at_root(
    context: MigrationContext,
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, nodes = _chain(context, forward, backward)
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    await _run_back(nodes[-1], 3)
    assert [name for name, _ in backward] == ["b3", "b2", "b1"]
    assert await _current_names(context.database) == ["root"]


async def test_backward_with_distance_stops_in_the_middle(
    context: MigrationContext,
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, nodes = _chain(context, forward, backward)
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    await _run_back(nodes[-1], 1)
    assert [name for name, _ in backward] == ["b3"]
    assert await _current_names(context.database) == ["002.py"]


async def test_backward_when_nothing_is_applied_does_nothing(
    context: MigrationContext, caplog: pytest.LogCaptureFixture
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, _ = _chain(context, forward, backward)
    with caplog.at_level("INFO"):
        await root.run(
            BACKWARD, allow_index_dropping=False, use_transaction=False
        )
    assert backward == []
    assert await _all_names(context.database) == []
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.levelname == "INFO"
    ]
    assert "Nothing is applied, there is nothing to undo" in messages
    assert not any(
        message.startswith("Running migrations") for message in messages
    )


async def test_second_backward_run_after_reaching_the_start_does_nothing(
    context: MigrationContext,
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, nodes = _chain(context, forward, backward)
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    await nodes[-1].run(
        BACKWARD, allow_index_dropping=False, use_transaction=False
    )
    before = await _all_names(context.database)
    await root.run(BACKWARD, allow_index_dropping=False, use_transaction=False)
    assert len(backward) == 3
    assert await _all_names(context.database) == before


async def test_backward_step_without_backward_class_is_an_error(
    context: MigrationContext,
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, nodes = _chain(
        context, forward, backward, backward_missing=("003.py",)
    )
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    before = await _all_names(context.database)
    with pytest.raises(MigrationError) as caught:
        await nodes[-1].run(
            BACKWARD, allow_index_dropping=False, use_transaction=False
        )
    assert (
        "The migration 003.py has no Backward class, so it cannot be undone. "
        "Nothing was changed"
    ) in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Add a Backward class to the migration to undo it."
    )
    assert backward == []
    assert await _all_names(context.database) == before


async def test_forward_step_without_forward_class_is_an_empty_migration(
    context: MigrationContext,
) -> None:
    node = _node(context, "empty.py", forward_class=None)
    await node.run_forward(allow_index_dropping=False, use_transaction=False)
    assert await _current_names(context.database) == ["empty.py"]


async def test_empty_backward_class_is_an_empty_undo(
    context: MigrationContext,
) -> None:
    class Backward:
        pass

    root = _node(context, "root")
    node = _node(
        context, "one.py", backward_class=Backward, prev_migration=root
    )
    await node.run_backward(allow_index_dropping=False, use_transaction=False)
    assert await _current_names(context.database) == ["root"]


async def test_direct_run_backward_without_backward_class_is_an_error(
    context: MigrationContext,
) -> None:
    root = _node(context, "root")
    node = _node(
        context, "missing.py", backward_class=None, prev_migration=root
    )
    with pytest.raises(MigrationError) as caught:
        await node.run_backward(
            allow_index_dropping=False, use_transaction=False
        )
    assert (
        "The migration missing.py has no Backward class, so it cannot be undone"
    ) in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Add a Backward class to the migration, or do not undo it."
    )
    assert await _all_names(context.database) == []


@pytest.mark.parametrize("distance", [0, 2, 3])
async def test_a_rollback_over_a_file_without_backward_changes_nothing(
    context: MigrationContext, distance: int
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, nodes = _chain(
        context, forward, backward, backward_missing=("002.py",)
    )
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    before = await _all_names(context.database)
    with pytest.raises(MigrationError) as caught:
        await _run_back(nodes[-1], distance)
    assert (
        "The migration 002.py has no Backward class, so it cannot be undone. "
        "Nothing was changed"
    ) in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Add a Backward class to the migration to undo it."
    )
    assert backward == []
    assert await _all_names(context.database) == before


async def test_a_rollback_that_stops_before_the_file_without_backward_works(
    context: MigrationContext,
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, nodes = _chain(
        context, forward, backward, backward_missing=("002.py",)
    )
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    await _run_back(nodes[-1], 1)
    assert [name for name, _ in backward] == ["b3"]
    assert await _current_names(context.database) == ["002.py"]


async def test_a_missing_backward_class_of_the_first_file_is_refused_early(
    context: MigrationContext,
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, nodes = _chain(
        context, forward, backward, backward_missing=("001.py",)
    )
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    before = await _all_names(context.database)
    with pytest.raises(MigrationError) as caught:
        await _run_back(nodes[-1], 0)
    assert (
        "The migration 001.py has no Backward class, so it cannot be undone. "
        "Nothing was changed"
    ) in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Add a Backward class to the migration to undo it."
    )
    assert backward == []
    assert await _all_names(context.database) == before


async def test_a_forward_run_does_not_ask_for_backward_classes(
    context: MigrationContext,
) -> None:
    forward: list[tuple[str, Any]] = []
    backward: list[tuple[str, Any]] = []
    root, _ = _chain(
        context,
        forward,
        backward,
        backward_missing=("001.py", "002.py", "003.py"),
    )
    await root.run(FORWARD, allow_index_dropping=False, use_transaction=False)
    assert [name for name, _ in forward] == ["f1", "f2", "f3"]
