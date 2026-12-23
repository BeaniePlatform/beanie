"""Feature tests for live notebook right revocation, renewal, relay-first teardown, and watch isolation."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest

from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.http import RunnerClient, build_app
from beanie.notebook._container.limits import DEFAULTS
from beanie.notebook._container.runner import Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.platform.admin._notebook_container import (
    ContainerNotebooks,
    NotebookGateway,
)
from tests.support.notebook_runner import RecordingJournal
from tests.support.servers import closed_url

pytestmark = pytest.mark.feature

IMAGE = "registry.example/beanie-notebook@sha256:" + "d" * 64
TOKEN = "t" * 40


class RecordingRelay:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def open(
        self, session_id: str, person: str, *, uid: int | None = None
    ) -> str:
        return f"/run/beanie/relay/{session_id}.sock"

    async def close(self, session_id: str) -> None:
        self.log.append("relay close")

    async def close_all(self) -> None:
        return None


class RecordingEngine(FakeExecutor):
    def __init__(self, log: list[str]) -> None:
        super().__init__(kernel=True)
        self.log = log

    async def stop(self, handle: Any) -> None:
        self.log.append("container stop")
        await super().stop(handle)


class LiveRights:
    """Mutable rights table read live on every check."""

    def __init__(self, *people: str) -> None:
        self.people: set[str] = set(people)
        self.asked: list[str] = []
        self.broken: bool = False

    async def __call__(self, person: str) -> bool:
        self.asked.append(person)
        if self.broken:
            raise RuntimeError("the accounts are not reachable")
        return person in self.people


@pytest.fixture
async def world() -> AsyncIterator[SimpleNamespace]:
    log: list[str] = []
    journal = RecordingJournal()
    gateway = NotebookGateway(SimpleNamespace(journal=journal), "g" * 40)
    engine = RecordingEngine(log)
    runner = Runner(
        engine,
        RunnerConfig(
            runner_id="r1",
            images={"default": IMAGE},
            defaults=DEFAULTS,
            caps=DEFAULTS,
            relay_directory="/run/beanie/relay",
            lease_seconds=30.0,
        ),
        gateway,
        relay=RecordingRelay(log),
        start_timeout=2,
        cancel_grace=0.2,
    )
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=build_app(runner, TOKEN)),
        base_url="http://runner",
    )
    client = RunnerClient("http://runner", TOKEN, client=http)
    rights = LiveRights("alice")
    books = ContainerNotebooks(client, gateway, allowed=rights)
    yield SimpleNamespace(
        log=log,
        journal=journal,
        engine=engine,
        runner=runner,
        client=client,
        rights=rights,
        books=books,
        gateway=gateway,
    )
    await books.close()
    await runner.close()
    await http.aclose()


async def test_a_person_without_the_right_gets_no_container(
    world: SimpleNamespace,
) -> None:
    world.rights.people.clear()
    book = world.books.create("alice")
    cell = await book.run("c1")
    assert cell.status == "error"
    assert "no longer have the right" in cell.note
    assert world.engine.containers == {}
    assert world.journal.entries == []


async def test_the_right_is_looked_at_again_for_every_cell(
    world: SimpleNamespace,
) -> None:
    book = world.books.create("alice")
    assert (await book.run("c1")).status == "ok"
    asked = len(world.rights.asked)
    assert (await book.run("c1")).status == "ok"
    assert len(world.rights.asked) > asked


async def test_a_cell_after_the_right_went_is_refused_and_the_container_ends(
    world: SimpleNamespace,
) -> None:
    book = world.books.create("alice")
    assert (await book.run("c1")).status == "ok"
    world.log.clear()
    world.rights.people.clear()
    cell = await book.run("c1")
    assert cell.status == "error"
    assert world.log == ["relay close", "container stop"]
    assert world.runner.table.sessions() == []


async def test_the_pass_revokes_a_session_whose_person_lost_the_right(
    world: SimpleNamespace,
) -> None:
    book = world.books.create("alice")
    await book.run("c1")
    world.log.clear()
    world.rights.people.clear()
    await world.books.check_owners()
    assert world.log == ["relay close", "container stop"]
    assert world.runner.table.sessions() == []
    assert not book.process.alive
    assert world.runner.table.stopped[-1][1] == "revoked"
    assert (await book.run("c1")).status == "error"


async def test_a_long_cell_ends_within_seconds_when_the_right_goes(
    world: SimpleNamespace,
) -> None:
    book = world.books.create("alice")
    await book.run("c1")
    kernel = next(iter(world.engine.kernels.values()))
    kernel.program = lambda k, m: None
    running = asyncio.create_task(book.run("c1"))
    await asyncio.sleep(0.2)
    assert not running.done()
    world.log.clear()
    world.rights.people.clear()
    started = time.monotonic()
    await world.books.check_owners()
    await asyncio.wait_for(running, 5)
    assert time.monotonic() - started < 5
    assert world.log[:2] == ["relay close", "container stop"]
    assert world.runner.table.sessions() == []


async def test_a_person_who_keeps_the_right_is_renewed_not_revoked(
    world: SimpleNamespace,
) -> None:
    book = world.books.create("alice")
    await book.run("c1")
    session = world.runner.table.sessions()[0]
    session.lease_until = 1.0
    await world.books.check_owners()
    assert session.lease_until > 1.0
    assert world.runner.table.sessions() == [session]


async def test_only_the_person_who_lost_it_loses_the_session(
    world: SimpleNamespace,
) -> None:
    world.rights.people.add("bob")
    one = world.books.create("alice")
    two = world.books.create("bob")
    await one.run("c1")
    await two.run("c1")
    world.rights.people.discard("alice")
    await world.books.check_owners()
    assert [s.person for s in world.runner.table.sessions()] == ["bob"]


async def test_a_right_that_cannot_be_read_counts_as_gone(
    world: SimpleNamespace,
) -> None:
    book = world.books.create("alice")
    await book.run("c1")
    world.rights.broken = True
    await world.books.check_owners()
    assert world.runner.table.sessions() == []
    assert not book.process.alive


async def test_a_runner_that_does_not_answer_is_not_fatal_to_the_pass(
    world: SimpleNamespace,
) -> None:
    async with httpx2.AsyncClient(base_url=closed_url()) as http:
        unreachable = RunnerClient(closed_url(), TOKEN, client=http)
        books = ContainerNotebooks(
            unreachable, world.gateway, allowed=world.rights
        )
        book = books.create("alice")
        book.process._session = "s-alice"
        await books.check_owners()
        assert book.process.alive


async def test_a_session_the_runner_forgot_is_forgotten_by_the_panel(
    world: SimpleNamespace,
) -> None:
    book = world.books.create("alice")
    await book.run("c1")
    session = world.runner.table.sessions()[0]
    await world.runner.table.stop(session.id, "idle")
    await world.books.check_owners()
    assert not book.process.alive


async def test_the_watch_runs_by_itself_and_stops_on_close(
    world: SimpleNamespace,
) -> None:
    watching = ContainerNotebooks(
        world.client,
        world.gateway,
        allowed=world.rights,
        watch_seconds=0.05,
    )
    book = watching.create("alice")
    await book.run("c1")
    await watching.open()
    world.rights.people.clear()
    for _ in range(100):
        if not world.runner.table.sessions():
            break
        await asyncio.sleep(0.05)
    assert world.runner.table.sessions() == []
    watcher = watching._watcher
    await watching.close()
    assert watcher is not None
    assert watcher.done()


async def test_without_a_right_model_the_pass_only_renews(
    world: SimpleNamespace,
) -> None:
    books = ContainerNotebooks(world.client, world.gateway, allowed=None)
    book = books.create("alice")
    await book.run("c1")
    await books.check_owners()
    assert len(world.runner.table.sessions()) == 1
    await books.close()


class HangingRunnerClient:
    """Runner client whose `renew` and `stop` hang for one chosen owner."""

    def __init__(self, hang_for: str) -> None:
        self.hang_for = hang_for
        self.renewed: list[str] = []
        self.stopped: list[tuple[str, str]] = []

    async def renew(self, session: str, person: str) -> None:
        if person == self.hang_for:
            await asyncio.sleep(30)
        self.renewed.append(person)

    async def stop(
        self, session: str, person: str, reason: str = "stop"
    ) -> None:
        if person == self.hang_for:
            await asyncio.sleep(30)
        self.stopped.append((person, reason))


def _stub_books(
    world: SimpleNamespace, client: Any, **options: Any
) -> ContainerNotebooks:
    books = ContainerNotebooks(
        client, world.gateway, allowed=world.rights, **options
    )
    for name in ("alice", "bob"):
        book = books.create(name)
        book.process._session = f"s-{name}"
    return books


async def test_one_call_that_hangs_does_not_stop_the_renewal_of_the_others(
    world: SimpleNamespace,
) -> None:
    world.rights.people.add("bob")
    client = HangingRunnerClient(hang_for="alice")
    books = _stub_books(world, client, call_seconds=0.3)
    started = time.monotonic()
    await books.check_owners()
    assert time.monotonic() - started < 3
    assert "bob" in client.renewed


async def test_a_revoke_that_hangs_is_cut_and_the_others_are_still_looked_at(
    world: SimpleNamespace,
) -> None:
    world.rights.people.clear()
    world.rights.people.add("alice")
    client = HangingRunnerClient(hang_for="bob")
    books = _stub_books(world, client, call_seconds=0.3)
    await asyncio.wait_for(books.check_owners(), 3)
    assert client.renewed == ["alice"]


async def test_the_calls_of_the_panel_to_the_runner_carry_a_short_timeout() -> (
    None
):
    seen: list[tuple[str, Any]] = []

    class RecordingHttp:
        async def request(
            self, method: str, path: str, **kwargs: Any
        ) -> httpx2.Response:
            seen.append((path, kwargs.get("timeout")))
            return httpx2.Response(204)

    client = RunnerClient("http://runner", TOKEN, client=RecordingHttp())
    await client.renew("s1", "alice")
    await client.stop("s1", "alice", "revoked")
    assert [timeout for _, timeout in seen] == [5.0, 5.0]
