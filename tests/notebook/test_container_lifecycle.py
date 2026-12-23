"""Feature tests for container session lifecycle: cleanup races, concurrent stop,
stopping state, and epoch invalidation."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from beanie.exceptions import ContainerError, ProtocolError
from beanie.notebook._container.executor import ContainerInfo
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.limits import Limits
from beanie.notebook._container.profile import ContainerSpec
from beanie.notebook._container.runner import Runner
from beanie.notebook._container.sessions import (
    RunnerConfig,
    Session,
    SessionTable,
)

pytestmark = pytest.mark.feature

DIGEST_IMAGE = "beanie-notebook@sha256:" + "a" * 64


class _RecordingPanel:
    """In-memory PanelEvents sink recording every emitted runner event."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def event(self, event: dict[str, Any]) -> None:
        self.events.append(event)


def _config(
    *,
    per_person: int = 2,
    total: int = 10,
) -> RunnerConfig:
    return RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
        defaults=Limits(per_person=per_person, total=total),
        caps=Limits(per_person=per_person, total=total),
    )


# -- cleanup race with concurrent start ---------------------------------------


class _PausedListExecutor(FakeExecutor):
    """FakeExecutor that pauses list_labeled on events to reproduce cleanup races."""

    def __init__(self) -> None:
        super().__init__(kernel=True)
        self.in_list = asyncio.Event()
        self.allow_list = asyncio.Event()

    async def list_labeled(
        self, label: str, value: str
    ) -> list[ContainerInfo]:
        self.in_list.set()
        await self.allow_list.wait()
        return await super().list_labeled(label, value)


async def test_cleanup_preserves_session_started_during_list_labeled() -> None:
    """cleanup removes real orphans while preserving a session started while list_labeled awaited."""
    executor = _PausedListExecutor()
    orphan = executor.add_orphan(runner="runner-a", session="orphan-1")
    table = SessionTable(executor, _config())

    cleanup_task = asyncio.create_task(table.cleanup())
    await asyncio.wait_for(executor.in_list.wait(), timeout=2.0)

    session = await table.start("alice", "nb-1")
    executor.allow_list.set()
    removed = await asyncio.wait_for(cleanup_task, timeout=2.0)

    assert orphan in removed
    assert (await executor.status(orphan)).state == "gone"
    assert session.handle not in removed
    assert (await executor.status(session.handle)).state == "running"
    assert table.get(session.id, "alice") is session


class _PausedStartAndListExecutor(FakeExecutor):
    """FakeExecutor where start creates the container then pauses before returning."""

    def __init__(self) -> None:
        super().__init__(kernel=True)
        self.in_list = asyncio.Event()
        self.allow_list = asyncio.Event()
        self.container_created = asyncio.Event()
        self.allow_start_return = asyncio.Event()

    async def start(self, spec: ContainerSpec) -> str:
        handle = await super().start(spec)
        self.container_created.set()
        await self.allow_start_return.wait()
        return handle

    async def list_labeled(
        self, label: str, value: str
    ) -> list[ContainerInfo]:
        self.in_list.set()
        await self.allow_list.wait()
        return await super().list_labeled(label, value)


async def test_cleanup_preserves_container_still_starting_during_list_labeled() -> (
    None
):
    """cleanup preserves a container still in _starting when list_labeled finishes, then cleans real orphans."""
    executor = _PausedStartAndListExecutor()
    orphan = executor.add_orphan(runner="runner-a", session="orphan-2")
    table = SessionTable(executor, _config())

    cleanup_task = asyncio.create_task(table.cleanup())
    await asyncio.wait_for(executor.in_list.wait(), timeout=2.0)

    start_task = asyncio.create_task(table.start("alice", "nb-1"))
    await asyncio.wait_for(executor.container_created.wait(), timeout=2.0)

    # list_labeled returns while start_task is still in _starting.
    executor.allow_list.set()
    removed = await asyncio.wait_for(cleanup_task, timeout=2.0)

    executor.allow_start_return.set()
    session = await asyncio.wait_for(start_task, timeout=2.0)

    assert session.handle not in removed
    assert (await executor.status(session.handle)).state == "running"

    # Once start is done, cleanup still removes the real orphan and keeps the live session.
    removed_after = await table.cleanup()
    assert orphan in removed or orphan in removed_after
    assert (await executor.status(orphan)).state == "gone"
    assert session.handle not in removed_after
    assert (await executor.status(session.handle)).state == "running"


# -- Concurrent stop deduplication --------------------------------------------


class _PausedStopExecutor(FakeExecutor):
    """FakeExecutor that counts stop calls and pauses the first stop on an Event."""

    def __init__(self) -> None:
        super().__init__(kernel=True)
        self.stop_calls: list[str] = []
        self.in_stop = asyncio.Event()
        self.allow_stop = asyncio.Event()

    async def stop(self, handle: str) -> None:
        self.stop_calls.append(handle)
        if len(self.stop_calls) == 1:
            self.in_stop.set()
            await self.allow_stop.wait()
        await super().stop(handle)


async def test_concurrent_session_stop_deduplicates_executor_call_and_journal_event() -> (
    None
):
    """Two concurrent SessionTable.stop calls run executor.stop once and emit one on_stopped callback."""
    executor = _PausedStopExecutor()
    stopped_events: list[tuple[str, str]] = []

    async def on_stopped(session: Session, reason: str) -> None:
        await asyncio.sleep(0)
        stopped_events.append((session.id, reason))

    table = SessionTable(executor, _config(), on_stopped=on_stopped)
    session = await table.start("alice", "nb-1")

    first = asyncio.create_task(table.stop(session.id, "stop"))
    await asyncio.wait_for(executor.in_stop.wait(), timeout=2.0)

    second = asyncio.create_task(table.stop(session.id, "idle"))
    await asyncio.sleep(0.05)

    executor.allow_stop.set()
    await asyncio.wait_for(asyncio.gather(first, second), timeout=2.0)

    assert executor.stop_calls == [session.handle]
    assert table.stopped == [(session.id, "stop")]
    assert stopped_events == [(session.id, "stop")]


async def test_cancelled_first_stop_caller_keeps_dedup_until_stop_finishes() -> (
    None
):
    """Cancelling the first stop() caller does not let a second concurrent stop() spawn a duplicate stop."""
    executor = _PausedStopExecutor()
    stopped_events: list[tuple[str, str]] = []

    async def on_stopped(session: Session, reason: str) -> None:
        await asyncio.sleep(0)
        stopped_events.append((session.id, reason))

    table = SessionTable(executor, _config(), on_stopped=on_stopped)
    session = await table.start("alice", "nb-1")

    first = asyncio.create_task(table.stop(session.id, "stop"))
    await asyncio.wait_for(executor.in_stop.wait(), timeout=2.0)

    # Cancel the first caller while _stop_once is still awaiting executor.stop.
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    # A second stop() arriving while _stop_once is still in flight must reuse it.
    second = asyncio.create_task(table.stop(session.id, "idle"))
    await asyncio.sleep(0.05)

    executor.allow_stop.set()
    await asyncio.wait_for(second, timeout=2.0)

    assert executor.stop_calls == [session.handle]
    assert table.stopped == [(session.id, "stop")]
    assert stopped_events == [(session.id, "stop")]


async def test_concurrent_session_stop_propagates_engine_failure_without_duplicate_call() -> (
    None
):
    """When an in-flight stop fails, a concurrent stop awaits it, sees the error, and makes no second call."""
    executor = _PausedStopExecutor()
    table = SessionTable(executor, _config())
    session = await table.start("alice", "nb-1")

    executor.fail["stop"] = 1
    first = asyncio.create_task(table.stop(session.id, "stop"))
    await asyncio.wait_for(executor.in_stop.wait(), timeout=2.0)

    second = asyncio.create_task(table.stop(session.id, "idle"))
    await asyncio.sleep(0.05)

    executor.allow_stop.set()
    results = await asyncio.wait_for(
        asyncio.gather(first, second, return_exceptions=True), timeout=2.0
    )

    assert executor.stop_calls == [session.handle]
    assert session.state == "stopping"
    assert table.stopped == []
    for result in results:
        assert isinstance(result, ContainerError)
        assert result.beanie_code == "engine"
        assert result.beanie_hint == "The runner tries again."


async def test_concurrent_runner_stop_emits_single_notebook_stop_event() -> (
    None
):
    """Concurrent Runner.stop and table.stop emit only one notebook_stop event to the panel."""
    executor = _PausedStopExecutor()
    panel = _RecordingPanel()
    runner = Runner(executor, _config(), panel)

    try:
        started = await runner.start("alice", "nb-1")
        handle = started["session"]
        running_session = runner.table.sessions()[0]
        assert runner.table.of_person("alice") is running_session
        assert runner.table.any_of_person("bob") is None
        assert runner.table.find(running_session.id, "bob") is None
        session_id = runner.table.sessions()[0].id

        first = asyncio.create_task(runner.stop(handle, "alice", "stop"))
        await asyncio.wait_for(executor.in_stop.wait(), timeout=2.0)

        second = asyncio.create_task(runner.table.stop(session_id, "idle"))
        await asyncio.sleep(0.05)

        executor.allow_stop.set()
        await asyncio.wait_for(asyncio.gather(first, second), timeout=2.0)
        # Drain event queue cleanly.
        await asyncio.wait_for(runner._events.join(), timeout=2.0)

        stop_events = [
            e for e in panel.events if e.get("event") == "notebook_stop"
        ]
        assert len(stop_events) == 1
        assert stop_events[0]["reason"] == "stop"
        assert executor.stop_calls == ["fake-1"]
    finally:
        await runner.close()


# -- Stopping state visibility, start hints, and retryable stop ---------------


@pytest.mark.parametrize("per_person", [1, 2])
async def test_stopping_session_has_consistent_visibility_start_hint_and_retryable_stop(
    per_person: int,
) -> None:
    """A stopping session stays visible, blocks starting same/other notebooks honestly, and retries on stop()."""
    executor = FakeExecutor(kernel=True)
    panel = _RecordingPanel()
    runner = Runner(executor, _config(per_person=per_person), panel)

    try:
        started = await runner.start("alice", "nb-1")
        handle = started["session"]
        running_session = runner.table.sessions()[0]
        assert runner.table.of_person("alice") is running_session
        assert runner.table.any_of_person("bob") is None
        assert runner.table.find(running_session.id, "bob") is None

        # Engine refuses the first stop -> session transitions to 'stopping'.
        executor.fail["stop"] = 1
        with pytest.raises(ContainerError) as stop_exc:
            await runner.stop(handle, "alice")
        assert stop_exc.value.beanie_code == "engine"
        assert stop_exc.value.beanie_hint == "The runner tries again."

        # Visibility: stopping session is still listed and queryable via status,
        # while running-only lookups (table.get / table.of_person) exclude it.
        listed = runner.sessions_of("alice")
        assert len(listed) == 1
        assert listed[0]["session"] == handle
        assert listed[0]["state"] == "stopping"
        assert runner.status(handle, "alice")["state"] == "stopping"
        session_id = runner.table.sessions()[0].id
        assert runner.table.get(session_id, "alice") is None
        assert runner.table.of_person("alice") is None
        with pytest.raises(ContainerError) as other_exc:
            runner.status(handle, "bob")
        assert other_exc.value.beanie_code == "gone"

        # Starting the same notebook or a second notebook must refuse with 'stopping' code and honest hint.
        for nb_name in ("nb-1", "nb-2"):
            with pytest.raises(ContainerError) as start_exc:
                await runner.start("alice", nb_name)
            start_error = start_exc.value
            assert start_error.beanie_code == "stopping"
            assert "stopping" in str(start_error).lower()
            assert "running container already" not in str(start_error).lower()
            hint = (start_error.beanie_hint or "").lower()
            assert "wait" in hint or "stopping" in hint
            assert "stop or restart it" not in hint

        # Running a cell on a stopping session is refused with 'stopping' code and message.
        with pytest.raises(ContainerError) as run_exc:
            await runner.run(handle, "alice", "c1", "1 + 1")
        assert run_exc.value.beanie_code == "stopping"
        assert "stopping" in str(run_exc.value).lower()
        assert "wait" in (run_exc.value.beanie_hint or "").lower()

        # Retrying runner.stop() once the engine recovers completes the stop and removes the session.
        await runner.stop(handle, "alice")
        assert runner.sessions_of("alice") == []
        assert runner.table.sessions() == []
        with pytest.raises(ContainerError) as gone_exc:
            runner.status(handle, "alice")
        assert gone_exc.value.beanie_code == "gone"
    finally:
        await runner.close()


async def test_multi_notebook_stop_and_start_failure_closes_only_one_kernel() -> (
    None
):
    """Stopping or failing to start a second notebook drops only its kernel while keeping the first running."""
    executor = FakeExecutor(kernel=True)
    panel = _RecordingPanel()
    runner = Runner(executor, _config(per_person=2), panel)

    try:
        nb1 = await runner.start("alice", "nb-1")
        nb2 = await runner.start("alice", "nb-2")

        # Stopping nb-2 drops only its kernel; nb-1 remains running.
        await runner.stop(nb2["session"], "alice")
        assert [s["notebook"] for s in runner.sessions_of("alice")] == ["nb-1"]

        # Failing to start a second notebook during _give (oversized models) drops nb-2 and closes its kernel.
        with pytest.raises(ProtocolError):
            await runner.start(
                "alice",
                "nb-2",
                models="x" * 1_100_000,
            )
        assert [s["notebook"] for s in runner.sessions_of("alice")] == ["nb-1"]
        assert runner.status(nb1["session"], "alice")["state"] == "running"

        # stop_person stops all remaining sessions for alice.
        await runner.stop_person("alice", "signout")
        assert runner.sessions_of("alice") == []
    finally:
        await runner.close()


# -- Runner.close closes its executor -----------------------------------------


class _ClosableFakeExecutor(FakeExecutor):
    """FakeExecutor tracking whether Runner.close() called executor.close()."""

    def __init__(self) -> None:
        super().__init__(kernel=True)
        self.closed = False

    async def close(self) -> None:
        await asyncio.sleep(0)
        self.closed = True


async def test_runner_close_closes_executor() -> None:
    """Runner.close() shuts down its executor so thread pools and clients do not leak."""
    executor = _ClosableFakeExecutor()
    panel = _RecordingPanel()
    runner = Runner(executor, _config(), panel)

    await runner.close()
    assert executor.closed is True
