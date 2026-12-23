"""Feature tests for multi-pod container notebooks: lease-only runner,
MongoDB session tracking, and server-mode FileStore refusal."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from pymongo.errors import DuplicateKeyError

from beanie.exceptions import AdminSettingsError, ContainerError
from beanie.notebook._container.fake import FakeExecutor, FakeKernel
from beanie.notebook._container.http import RunnerClient, build_app
from beanie.notebook._container.pool import RunnerPool
from beanie.notebook._container.runner import Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.notebook._kernel import protocol
from beanie.notebook._limits import LIMITS
from beanie.platform.access import RunMode
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.admin import AdminConfig, NotebookMode, create_admin_app
from beanie.platform.admin._notebook_container import (
    ContainerNotebooks,
    ContainerProcess,
    NotebookGateway,
)
from beanie.platform.admin._notebook_setup import _notebook_store
from beanie.platform.admin._notebook_store import CollectionStore
from tests.support.database import unique_database_name
from tests.support.servers import closed_url

pytestmark = pytest.mark.feature

DIGEST_IMAGE = "beanie-notebook@sha256:" + "a" * 64
RUNNER_TOKEN = "r" * 40
GATEWAY_TOKEN = "g" * 40
AUTH_HEADERS = {"Authorization": f"Bearer {RUNNER_TOKEN}"}


class _NullPanel:
    async def event(self, event: dict[str, Any]) -> None:
        return None


class _RoutingPanel:
    """Delivers runner events to whichever gateway pod is selected."""

    def __init__(self) -> None:
        self.target: NotebookGateway | None = None

    async def event(self, event: dict[str, Any]) -> None:
        if self.target is not None:
            await self.target.event(event)


def _panel_state(db: Any, service_collection: str = "_beanie_admin") -> Any:
    async def ensure(_: Any = None) -> Any:
        await asyncio.sleep(0)
        return db

    return SimpleNamespace(
        journal=Journal(db),
        database=db,
        ensure=ensure,
        config=SimpleNamespace(service_collection=service_collection),
    )


def _make_http_client(runner: Runner) -> RunnerClient:
    app = build_app(runner, RUNNER_TOKEN)
    http_client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://runner",
    )
    return RunnerClient("http://runner", RUNNER_TOKEN, client=http_client)


def _make_pod(
    runner: Runner,
    db: Any,
    *,
    collection: str = "_beanie_admin",
    idle: float = 1800.0,
) -> tuple[ContainerNotebooks, NotebookGateway]:
    state = _panel_state(db, collection)
    gateway = NotebookGateway(state, GATEWAY_TOKEN)
    client = _make_http_client(runner)

    async def cards() -> Any:
        await asyncio.sleep(0)
        return db[f"{collection}_notebooks"]

    books = ContainerNotebooks(
        client,
        gateway,
        idle=idle,
        store=CollectionStore(cards, LIMITS),
    )
    return books, gateway


@pytest.fixture
async def clean_db(cli: Any) -> AsyncIterator[Any]:
    name = unique_database_name("nb_multipod")
    yield cli[name]
    await cli.drop_database(name)


# -- F1: lease-only runner (no epoch / reset / panel_id binding) --------------


async def test_two_panel_pods_share_one_runner_without_killing_sessions(
    clean_db: Any,
) -> None:
    """Starting a second panel pod against the same runner must not reset or
    kill Pod A's containers, and Pod B must be able to start its own containers."""
    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-shared",
            images={"default": DIGEST_IMAGE},
            lease_seconds=30.0,
        ),
        _NullPanel(),
        start_timeout=2.0,
    )
    pod_a, _ = _make_pod(runner, clean_db)
    pod_b, _ = _make_pod(runner, clean_db)
    try:
        await pod_a.open()
        book_a = pod_a.create("ana", title="Shared work")
        book_a.set_code("c1", "x = 41")
        ran = await book_a.run("c1")
        assert ran.status == "ok"
        assert len(executor.containers) == 1

        # Pod B starts up (rolling deploy / scale-out): must NOT kill Pod A's container.
        await pod_b.open()
        assert len(executor.containers) == 1

        # Pod B starts and runs its own notebook on the same runner without epoch/panel refusal.
        book_bob = pod_b.create("bob", title="Bob on Pod B")
        book_bob.set_code("c1", "y = 7")
        ran_bob = await book_bob.run("c1")
        assert ran_bob.status == "ok"
        assert len(executor.containers) == 2

        # Pod A's container is still alive and keeps its kernel state.
        c2 = book_a.add_cell()
        book_a.set_code(c2.id, "x + 1")
        ran2 = await book_a.run(c2.id)
        assert ran2.status == "ok"
        assert ran2.outputs[0]["text"] == "x + 1"
    finally:
        await pod_a.close()
        await pod_b.close()
        await runner.close()


async def test_runner_http_removes_epoch_endpoint_and_keeps_lease_cleanup() -> (
    None
):
    """POST /epoch is removed; sessions start without epoch and still end when lease expires."""
    now = [100.0]
    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-lease",
            images={"default": DIGEST_IMAGE},
            lease_seconds=10.0,
        ),
        _NullPanel(),
        start_timeout=2.0,
        clock=lambda: now[0],
    )
    app = build_app(runner, RUNNER_TOKEN)
    try:
        assert not hasattr(runner, "new_epoch")
        assert not hasattr(runner, "epoch")
        assert not hasattr(RunnerClient, "reset")
        assert not hasattr(RunnerPool, "reset")

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://runner",
        ) as http:
            epoch_res = await http.post(
                "/epoch",
                json={"epoch": "ep-1", "panel": "panel-1"},
                headers=AUTH_HEADERS,
            )
            assert epoch_res.status_code == 404

            started = await http.post(
                "/sessions",
                json={"person": "ana", "notebook": "nb-1"},
                headers=AUTH_HEADERS,
            )
            assert started.status_code == 201
            session_id = started.json()["session"]
            assert len(executor.containers) == 1

        # Advancing past lease_seconds without renewal reaps the container with reason 'lease'.
        now[0] += 15.0
        await runner.table.reap()
        assert executor.containers == {}
        assert (session_id, "lease") in runner.table.stopped
    finally:
        await runner.close()


# -- F2: MongoDB container_notebook session store across pods -----------------


async def test_session_store_unique_active_index_and_ttl(
    clean_db: Any,
) -> None:
    """ContainerSessionStore creates a TTL and a partial unique active index,
    enforces one active session per (owner, notebook), and handles edge cases."""
    from beanie.platform.admin._notebook_sessions import (
        ContainerSessionStore,
    )

    clock = [datetime(2090, 1, 1, 12, 0, tzinfo=UTC)]
    store = ContainerSessionStore(
        lambda: clean_db,
        "_beanie_admin",
        clock=lambda: clock[0],
    )

    await store.claim("sess-1", "ana", "nb-1", runner="http://r1")

    # Verify both MongoDB indexes exist with exact partialFilterExpression and TTL/unique options.
    indexes = await clean_db[
        "_beanie_admin_container_sessions"
    ].index_information()
    ttl_indexes = [
        spec
        for spec in indexes.values()
        if spec.get("key") == [("expires", 1)]
        and spec.get("expireAfterSeconds") == 0
        and "partialFilterExpression" not in spec
    ]
    assert len(ttl_indexes) == 1, indexes
    unique_indexes = [
        spec
        for spec in indexes.values()
        if spec.get("key") == [("owner", 1), ("notebook", 1)]
        and spec.get("unique") is True
        and spec.get("partialFilterExpression") == {"active": True}
    ]
    assert len(unique_indexes) == 1, indexes

    found = await store.find_active("ana", "nb-1")
    assert found is not None
    assert found.session_id == "sess-1"
    assert found.owner == "ana"
    assert found.notebook == "nb-1"
    assert found.runner == "http://r1"

    # Unique partial index blocks a second active session for the same (owner, notebook).
    with pytest.raises(DuplicateKeyError):
        await store.claim("sess-2", "ana", "nb-1", runner="http://r1")

    # Different notebook of same owner succeeds.
    await store.claim("sess-other", "ana", "nb-2", runner="http://r1")

    # Local mode (owner=None) is supported and enforces uniqueness per (None, notebook).
    await store.claim("sess-local", None, "nb-local", runner="http://r1")
    with pytest.raises(DuplicateKeyError):
        await store.claim(
            "sess-local-dup", None, "nb-local", runner="http://r1"
        )
    await store.mark_stopped("sess-local")
    assert await store.find_active(None, "nb-local") is None
    assert await store.lookup("sess-local") == (None, "nb-local")

    # Touch bumps expires forward.
    before = await clean_db["_beanie_admin_container_sessions"].find_one(
        {"session_id": "sess-1"}
    )
    assert before is not None
    assert "kind" not in before
    clock[0] += timedelta(minutes=5)
    await store.touch("sess-1")
    after = await clean_db["_beanie_admin_container_sessions"].find_one(
        {"session_id": "sess-1"}
    )
    assert after is not None
    assert after["expires"] > before["expires"]

    # Marking a missing session stopped is a safe no-op; unknown lookup is None.
    await store.mark_stopped("nonexistent-session")
    assert await store.lookup("nonexistent-session") is None

    # Marking stopped frees the unique active slot while keeping lookup for delayed stop events.
    await store.mark_stopped("sess-1")
    assert await store.find_active("ana", "nb-1") is None
    assert await store.lookup("sess-1") == ("ana", "nb-1")

    # A new session for (ana, nb-1) can now be claimed immediately.
    await store.claim("sess-3", "ana", "nb-1", runner="http://r1")
    found_new = await store.find_active("ana", "nb-1")
    assert found_new is not None
    assert found_new.session_id == "sess-3"


async def test_pod_b_adopts_live_container_started_on_pod_a(
    clean_db: Any,
) -> None:
    """When Pod A starts a notebook container, Pod B adopts the same live
    session from MongoDB instead of starting a second container."""
    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-adopt",
            images={"default": DIGEST_IMAGE},
        ),
        _NullPanel(),
        start_timeout=2.0,
    )
    pod_a, _ = _make_pod(runner, clean_db)
    pod_b, _ = _make_pod(runner, clean_db)
    try:
        book_a = pod_a.create("ana", title="Adopt test")
        book_a.set_code("c1", "answer = 10")
        ran_a = await book_a.run("c1")
        assert ran_a.status == "ok"
        await pod_a.save(book_a)
        assert len(executor.containers) == 1

        # Pod B loads the saved notebook from MongoDB (fresh ContainerProcess, _session is None).
        await pod_b.load_owner("ana")
        book_b = pod_b.find("ana", book_a.id)
        assert book_b is not None
        assert isinstance(book_b.process, ContainerProcess)
        assert book_b.process.session is None

        c2 = book_b.add_cell()
        book_b.set_code(c2.id, "answer + 5")
        ran_b = await book_b.run(c2.id)
        assert ran_b.status == "ok"
        assert ran_b.outputs[0]["text"] == "answer + 5"
        assert len(executor.containers) == 1
        assert len(runner.sessions_of("ana")) == 1
        assert book_b.process.session == book_a.process.session
        # Adopting an existing live session must not write a second notebook.start journal entry.
        starts = [
            doc
            async for doc in clean_db[
                journal_collection("_beanie_admin")
            ].find({"action": "notebook.start"})
        ]
        assert len(starts) == 1
    finally:
        await pod_a.close()
        await pod_b.close()
        await runner.close()


async def test_concurrent_start_on_two_pods_adopts_winner_session(
    clean_db: Any,
) -> None:
    """When two pods race to start the same (owner, notebook), the loser stops
    any extra container and adopts the winner's session id."""
    from beanie.platform.admin._notebook_sessions import ContainerSessionStore

    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-race",
            images={"default": DIGEST_IMAGE},
        ),
        _NullPanel(),
        start_timeout=2.0,
    )
    pod_a, _ = _make_pod(runner, clean_db)
    pod_b, _ = _make_pod(runner, clean_db)
    try:
        book_a = pod_a.create("ana", title="Concurrent start")
        await pod_a.save(book_a)
        await pod_b.load_owner("ana")
        book_b = pod_b.find("ana", book_a.id)
        assert book_b is not None
        assert isinstance(book_a.process, ContainerProcess)
        assert isinstance(book_b.process, ContainerProcess)

        # Race both pods' start() concurrently against the same runner + MongoDB store.
        await asyncio.gather(book_a.process.start(), book_b.process.start())

        assert book_a.process.session is not None
        assert book_b.process.session == book_a.process.session
        assert len(executor.containers) == 1
        assert len(runner.sessions_of("ana")) == 1

        # Also test explicit DuplicateKeyError race when another pod claims between start and claim.
        store = ContainerSessionStore(lambda: clean_db, "_beanie_admin")
        stopped_extras: list[tuple[str, str, str]] = []

        class _RacingClient:
            async def start(
                self, person: str, notebook: str, **kw: Any
            ) -> dict[str, Any]:
                # Simulate winner claiming in MongoDB while our runner.start was in flight.
                await store.claim(
                    "winner-sess", "bob", "nb-race", runner="http://r1"
                )
                return {"session": "loser-sess"}

            async def stop(
                self, session: str, person: str, reason: str = "stop"
            ) -> None:
                stopped_extras.append((session, person, reason))

            async def status(
                self, session: str, person: str
            ) -> dict[str, Any]:
                await asyncio.sleep(0)
                return {"state": "running", "session": session}

        gw = NotebookGateway(_panel_state(clean_db), GATEWAY_TOKEN)
        loser_proc = ContainerProcess("bob", _RacingClient(), gw)
        loser_proc.notebook_id = "nb-race"
        await loser_proc.start()

        assert loser_proc.session == "winner-sess"
        assert stopped_extras == [("loser-sess", "bob", "stop")]

        # If status() fails with a non-'gone' error during adoption, start() re-raises it.
        class _DownStatusClient:
            async def status(
                self, session: str, person: str
            ) -> dict[str, Any]:
                raise ContainerError("runner down", "runner")

        down_proc = ContainerProcess("bob", _DownStatusClient(), gw)
        down_proc.notebook_id = "nb-race"
        with pytest.raises(ContainerError) as down_err:
            await down_proc.start()
        assert down_err.value.beanie_code == "runner"

        # If runner returns 'exists' without a Mongo row, _adopt_after_exists scans client.sessions().
        class _ExistsScanClient:
            def __init__(self, listed: list[dict[str, Any]]) -> None:
                self._listed = listed

            async def start(
                self, person: str, notebook: str, **kw: Any
            ) -> dict[str, Any]:
                raise ContainerError("exists", "exists")

            async def sessions(self, person: str) -> list[dict[str, Any]]:
                await asyncio.sleep(0)
                return self._listed

        gw_nostore = NotebookGateway(
            SimpleNamespace(journal=Journal(clean_db)), GATEWAY_TOKEN
        )
        scan_proc = ContainerProcess(
            "carol",
            _ExistsScanClient(
                [
                    {"notebook": "other", "session": "s-other"},
                    {"notebook": "nb-scan", "session": "s-scan"},
                ]
            ),
            gw_nostore,
        )
        scan_proc.notebook_id = "nb-scan"
        await scan_proc.start()
        assert scan_proc.session == "s-scan"

        # If 'exists' cannot find a matching session anywhere, the error re-raises.
        miss_proc = ContainerProcess(
            "carol", _ExistsScanClient([]), gw_nostore
        )
        miss_proc.notebook_id = "nb-miss"
        with pytest.raises(ContainerError) as miss_err:
            await miss_proc.start()
        assert miss_err.value.beanie_code == "exists"

        # If DuplicateKeyError occurs and the winner vanished before find_session, re-raise.
        class _VanishedWinnerGateway(NotebookGateway):
            async def find_session(
                self, owner: str | None, notebook: str
            ) -> str | None:
                await asyncio.sleep(0)
                return None

            async def claim_session(
                self,
                session: str,
                owner: str | None,
                notebook: str,
                *,
                runner: str = "",
            ) -> None:
                raise DuplicateKeyError("dup")

        class _SimpleClient:
            async def start(
                self, person: str, notebook: str, **kw: Any
            ) -> dict[str, Any]:
                await asyncio.sleep(0)
                return {"session": "s-vanish"}

            async def stop(
                self, session: str, person: str, reason: str = "stop"
            ) -> None:
                await asyncio.sleep(0)

        vanish_proc = ContainerProcess(
            "dave",
            _SimpleClient(),
            _VanishedWinnerGateway(_panel_state(clean_db), GATEWAY_TOKEN),
        )
        vanish_proc.notebook_id = "nb-vanish"
        with pytest.raises(DuplicateKeyError):
            await vanish_proc.start()
    finally:
        await pod_a.close()
        await pod_b.close()
        await runner.close()


async def test_stop_event_landing_on_other_pod_attributes_journal_to_owner(
    clean_db: Any,
) -> None:
    """A runner notebook_stop event delivered to Pod B attributes the journal
    entry to Pod A's owner and notebook and marks the MongoDB row stopped."""
    from beanie.platform.admin._notebook_sessions import ContainerSessionStore

    panel = _RoutingPanel()
    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-events",
            images={"default": DIGEST_IMAGE},
        ),
        panel,
        start_timeout=2.0,
    )
    pod_a, _gw_a = _make_pod(runner, clean_db)
    pod_b, gw_b = _make_pod(runner, clean_db)
    # Route runner stop events to Pod B, NOT Pod A.
    panel.target = gw_b
    store = ContainerSessionStore(lambda: clean_db, "_beanie_admin")
    try:
        book_a = pod_a.create("ana", title="Audit attribution")
        book_a.set_code("c1", "1 + 1")
        ran = await book_a.run("c1")
        assert ran.status == "ok"
        (session_info,) = runner.sessions_of("ana")
        session_id = session_info["session"]
        assert await store.find_active("ana", book_a.id) is not None

        # Trigger stop on runner; event goes to Pod B's gateway.
        await runner.stop(session_id, "ana", "idle")
        # Wait for the runner's async event drainer to deliver to Pod B.
        for _ in range(50):
            entry = await clean_db[
                journal_collection("_beanie_admin")
            ].find_one({"action": "notebook.stop"})
            if entry is not None:
                break
            await asyncio.sleep(0.05)
        entry = await clean_db[journal_collection("_beanie_admin")].find_one(
            {"action": "notebook.stop"}
        )
        assert entry is not None
        assert entry["user"] == "ana"
        assert entry["detail"]["notebook"] == book_a.id
        assert entry["detail"]["session"] == session_id
        assert entry["detail"]["reason"] == "idle"
        assert "note" not in entry["detail"]
        # MongoDB active row must be marked stopped when the stop event arrives on Pod B.
        assert await store.find_active("ana", book_a.id) is None
    finally:
        await pod_a.close()
        await pod_b.close()
        await runner.close()


async def test_pod_b_kills_and_cancels_container_started_on_pod_a(
    clean_db: Any,
) -> None:
    """Pod B cancels an in-flight cell and kills a container started on Pod A
    even when Pod B has _session=None."""
    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-kill",
            images={"default": DIGEST_IMAGE},
        ),
        _NullPanel(),
        start_timeout=2.0,
    )
    pod_a, _ = _make_pod(runner, clean_db)
    pod_b, _ = _make_pod(runner, clean_db)
    try:
        book_a = pod_a.create("ana", title="Remote stop")
        book_a.set_code("c1", "1")
        assert (await book_a.run("c1")).status == "ok"
        await pod_a.save(book_a)
        assert len(executor.containers) == 1

        # Script the kernel to hold the next cell open until cell.cancel arrives.
        kernel = next(iter(executor.kernels.values()))
        started_cell = asyncio.Event()
        inflight: list[tuple[str, str | None]] = []

        def hold_cell(_k: FakeKernel, msg: protocol.Message) -> None:
            inflight.append((str(msg.params["id"]), msg.params.get("kernel")))
            started_cell.set()

        orig_line = kernel._line

        def intercept_cancel(line: bytes) -> None:
            orig_line(line)
            decoded = protocol.decode(line)
            if decoded.method == protocol.Method.CELL_CANCEL and inflight:
                cell_id, kname = inflight.pop()
                kernel.done(cell_id, status="stopped", kernel=kname)

        kernel.program = hold_cell
        executor.script(kernel.handle, intercept_cancel)

        book_a.set_code("c1", "sleep_forever()")
        running_task = asyncio.create_task(book_a.run("c1"))
        await asyncio.wait_for(started_cell.wait(), timeout=2.0)

        # Pod B loads the notebook fresh (_session is None) and cancels the running cell.
        await pod_b.load_owner("ana")
        book_b = pod_b.find("ana", book_a.id)
        assert book_b is not None
        assert isinstance(book_b.process, ContainerProcess)
        assert book_b.process.session is None

        await book_b.process.send({"op": "cancel"})
        cancelled_cell = await asyncio.wait_for(running_task, timeout=2.0)
        assert cancelled_cell.status == "stopped"
        assert any(
            m.method == protocol.Method.CELL_CANCEL for m in kernel.seen
        )

        # Kill on Pod B must stop Pod A's container on the runner.
        await book_b.process.kill()
        assert executor.containers == {}
        assert runner.sessions_of("ana") == []
    finally:
        await pod_a.close()
        await pod_b.close()
        await runner.close()


async def test_logout_on_pod_b_stops_containers_started_on_pod_a(
    clean_db: Any,
) -> None:
    """end_session(owner) on Pod B stops containers started by that owner on
    Pod A and marks their MongoDB rows stopped without affecting other users."""
    from beanie.platform.admin._notebook_sessions import ContainerSessionStore

    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-logout",
            images={"default": DIGEST_IMAGE},
        ),
        _NullPanel(),
        start_timeout=2.0,
    )
    pod_a, _ = _make_pod(runner, clean_db)
    pod_b, _ = _make_pod(runner, clean_db)
    store = ContainerSessionStore(lambda: clean_db, "_beanie_admin")
    try:
        book_ana = pod_a.create("ana", title="Ana nb")
        book_ana.set_code("c1", "1")
        assert (await book_ana.run("c1")).status == "ok"

        book_bob = pod_a.create("bob", title="Bob nb")
        book_bob.set_code("c1", "2")
        assert (await book_bob.run("c1")).status == "ok"
        assert len(executor.containers) == 2

        # Pod B has never seen ana or bob in memory; ana logs out on Pod B.
        await pod_b.end_session("ana")
        assert runner.sessions_of("ana") == []
        assert await store.find_active("ana", book_ana.id) is None
        assert len(runner.sessions_of("bob")) == 1
        assert await store.find_active("bob", book_bob.id) is not None
        assert len(executor.containers) == 1
    finally:
        await pod_a.close()
        await pod_b.close()
        await runner.close()


async def test_stale_mongo_row_for_dead_container_is_replaced_on_start(
    clean_db: Any,
) -> None:
    """If MongoDB holds a row for a container that is already gone on the runner, start() replaces it cleanly."""
    from beanie.platform.admin._notebook_sessions import ContainerSessionStore

    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-stale",
            images={"default": DIGEST_IMAGE},
        ),
        _NullPanel(),
        start_timeout=2.0,
    )
    pod_b, _ = _make_pod(runner, clean_db)
    try:
        book = pod_b.create("ana", title="Stale row")
        store = ContainerSessionStore(lambda: clean_db, "_beanie_admin")
        await store.claim(
            "dead-session-id", "ana", book.id, runner="http://runner"
        )

        book.set_code("c1", "2 + 2")
        ran = await book.run("c1")
        assert ran.status == "ok"
        assert ran.outputs[0]["text"] == "2 + 2"
        live = await store.find_active("ana", book.id)
        assert live is not None
        assert live.session_id != "dead-session-id"
    finally:
        await pod_b.close()
        await runner.close()


# -- D14: loud error for RunMode.SERVER / EMBEDDED + FileStore / notebook_folder


@pytest.mark.parametrize(
    "run_mode,nb_mode",
    [
        (RunMode.SERVER, None),
        (RunMode.SERVER, NotebookMode.CONTAINER),
        (RunMode.EMBEDDED, None),
    ],
)
def test_shared_modes_refuse_notebook_folder(
    clean_db: Any, run_mode: RunMode, nb_mode: NotebookMode | None
) -> None:
    """Setting notebook_folder in SERVER or EMBEDDED mode (even with default
    notebook=None) raises AdminSettingsError with a clear hint."""
    extra: dict[str, Any] = {}
    if nb_mode is NotebookMode.CONTAINER:
        extra.update(
            notebook=NotebookMode.CONTAINER,
            notebook_runner=closed_url(),
            notebook_runner_token=RUNNER_TOKEN,
            notebook_gateway_token=GATEWAY_TOKEN,
        )
    config = AdminConfig(
        run=run_mode,
        secret="s" * 40,
        notebook_folder="/tmp/beanie-notebooks",
        **extra,
    )
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(
            database=clean_db,
            config=config,
            auth=(lambda _req: None) if run_mode is RunMode.EMBEDDED else None,
        )
    assert "notebook_folder" in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "notebook_folder" in hint
    assert "MongoDB" in hint

    # Direct _notebook_store also refuses notebook_folder in non-LOCAL mode.
    with pytest.raises(AdminSettingsError) as store_err:
        _notebook_store(_panel_state(clean_db), config)
    assert "notebook_folder" in str(store_err.value)
    assert "MongoDB" in (store_err.value.beanie_hint or "")


# -- Lifecycle & branch coverage for revoke, gone, watch renew, rollback, no-store


async def test_revoke_gone_send_watch_and_no_store_branches(
    clean_db: Any,
) -> None:
    """Cover revoke/gone/send/watch renew/mark_stopped, runner first-start
    rollback, and NotebookGateway no-store / direct-database branches."""
    from beanie.exceptions import ProtocolError
    from beanie.platform.admin._notebook_sessions import ContainerSessionStore

    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-branches",
            images={"default": DIGEST_IMAGE},
            lease_seconds=30.0,
        ),
        _NullPanel(),
        start_timeout=2.0,
    )
    pod_a, _ = _make_pod(runner, clean_db)
    store = ContainerSessionStore(lambda: clean_db, "_beanie_admin")
    try:
        # 1. revoke() stops container and marks MongoDB row stopped.
        book1 = pod_a.create("ana", title="Revoke test")
        book1.set_code("c1", "1")
        assert (await book1.run("c1")).status == "ok"
        assert await store.find_active("ana", book1.id) is not None
        assert isinstance(book1.process, ContainerProcess)
        await book1.process.revoke()
        assert book1.process.alive is False
        assert await store.find_active("ana", book1.id) is None

        # 2. send() ignores non-cancel op and no-op cancel when no session exists.
        await book1.process.send({"op": "noop"})
        await book1.process.send({"op": "cancel"})

        # 3. check_owners() renews lease + touches MongoDB row, then marks stopped on 'gone'.
        book2 = pod_a.create("ana", title="Watch and gone")
        book2.set_code("c1", "2")
        assert (await book2.run("c1")).status == "ok"
        assert isinstance(book2.process, ContainerProcess)
        live_session = book2.process.session
        assert live_session is not None
        await pod_a.check_owners()
        assert await store.find_active("ana", book2.id) is not None

        # Stop directly on runner so next run() hits 'gone' -> marks stopped.
        await runner.stop(live_session, "ana", "idle")
        with pytest.raises(ContainerError) as gone_err:
            await book2.process.run("c1", "3", 5.0)
        assert gone_err.value.beanie_code == "gone"
        assert book2.process.alive is False
        assert await store.find_active("ana", book2.id) is None

        # Start again, stop directly on runner, then check_owners() hits 'gone' -> forgets & marks stopped.
        book3 = pod_a.create("ana", title="Watch gone")
        book3.set_code("c1", "4")
        assert (await book3.run("c1")).status == "ok"
        assert isinstance(book3.process, ContainerProcess)
        sess3 = book3.process.session
        assert sess3 is not None
        await runner.stop(sess3, "ana", "idle")
        await pod_a.check_owners()
        assert book3.process.alive is False
        assert await store.find_active("ana", book3.id) is None

        # 4. end_session() on the pod that owns the live book closes it cleanly.
        book4 = pod_a.create("ana", title="Local logout")
        book4.set_code("c1", "5")
        assert (await book4.run("c1")).status == "ok"
        await pod_a.end_session("ana")
        assert runner.sessions_of("ana") == []
        assert await store.find_active("ana", book4.id) is None

        # 5. Runner.start() rollback stops the container with reason 'error' on first-start failure.
        with pytest.raises(ProtocolError):
            await runner.start("bob", "nb-fail", models="x" * 1_100_000)
        assert runner.sessions_of("bob") == []
        assert any(reason == "error" for _, reason in runner.table.stopped)

        # 6. NotebookGateway without store (no config.service_collection) is a clean no-op.
        gw_empty = NotebookGateway(
            SimpleNamespace(journal=None), GATEWAY_TOKEN
        )
        assert await gw_empty.find_session("ana", "nb") is None
        await gw_empty.claim_session("s", "ana", "nb")
        await gw_empty.touch_session("s")
        await gw_empty.mark_stopped("s")
        await gw_empty.mark_owner_stopped("ana")

        # 7. NotebookGateway with direct database (no ensure() attribute) builds store cleanly.
        gw_direct = NotebookGateway(
            SimpleNamespace(
                journal=None,
                database=clean_db,
                config=SimpleNamespace(service_collection="_beanie_admin"),
            ),
            GATEWAY_TOKEN,
        )
        await gw_direct.claim_session("s-direct", "carol", "nb-direct")
        assert await gw_direct.find_session("carol", "nb-direct") == "s-direct"
        await gw_direct.mark_stopped("s-direct")
    finally:
        await pod_a.close()
        await runner.close()


async def test_idle_reap_on_peer_pod_does_not_kill_active_container_on_other_pod(
    clean_db: Any,
) -> None:
    """Pod B's idle sweep must evict its own stale in-memory copy and stop any
    idle container it locally owns, without killing a container session that
    Pod A started and is actively using; Pod B's shutdown (close) must also
    leave Pod A's session alive."""
    from beanie.platform.admin._notebook_sessions import ContainerSessionStore

    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id="runner-idle-sweep",
            images={"default": DIGEST_IMAGE},
            lease_seconds=30.0,
        ),
        _NullPanel(),
        start_timeout=2.0,
    )
    pod_a, _ = _make_pod(runner, clean_db, idle=60.0)
    pod_b, _ = _make_pod(runner, clean_db, idle=0.05)
    store = ContainerSessionStore(lambda: clean_db, "_beanie_admin")
    try:
        # Pod A starts ana's container and saves the notebook.
        book_a = pod_a.create("ana", title="Shared book")
        book_a.set_code("c1", "value = 41\nvalue")
        first = await book_a.run("c1")
        assert first.status == "ok"
        await pod_a.save(book_a)
        assert isinstance(book_a.process, ContainerProcess)
        live_session = book_a.process.session
        assert live_session is not None
        active_before = await store.find_active("ana", book_a.id)
        assert active_before is not None
        assert active_before.session_id == live_session
        assert len(runner.sessions_of("ana")) == 1
        assert len(executor.containers) == 1
        ana_container_id = next(iter(executor.containers))

        # Pod B starts its own local container for bob (to verify reap() still
        # stops idle containers owned by Pod B itself).
        book_bob = pod_b.create("bob", title="Bob local book")
        book_bob.set_code("c1", "1 + 1")
        assert (await book_bob.run("c1")).status == "ok"
        await pod_b.save(book_bob)
        assert isinstance(book_bob.process, ContainerProcess)
        bob_session = book_bob.process.session
        assert bob_session is not None
        assert len(runner.sessions_of("bob")) == 1
        assert len(executor.containers) == 2
        bob_container_id = next(
            cid for cid in executor.containers if cid != ana_container_id
        )

        # Pod B lists ana's notebooks (loading an in-memory copy without a local session).
        await pod_b.load_owner("ana")
        book_b = pod_b.find("ana", book_a.id)
        assert book_b is not None
        assert isinstance(book_b.process, ContainerProcess)
        assert book_b.process.session is None

        # Let Pod B's books pass its idle threshold while ana actively works on Pod A.
        await asyncio.sleep(0.1)
        cell_two = book_a.add_cell()
        book_a.set_code(cell_two.id, "value + 1")
        second = await book_a.run(cell_two.id)
        assert second.status == "ok"

        # Pod B's idle sweep runs.
        await pod_b.reap()

        # Pod B must evict its idle in-memory copy of ana's book AND stop bob's
        # idle local container that Pod B owns.
        assert pod_b.find("ana", book_a.id) is None
        assert runner.sessions_of("bob") == []
        assert bob_container_id not in executor.containers

        # Pod A's container session for ana must still be alive on the runner and in MongoDB.
        assert len(runner.sessions_of("ana")) == 1
        active_after = await store.find_active("ana", book_a.id)
        assert active_after is not None
        assert active_after.session_id == live_session
        assert ana_container_id in executor.containers

        # Reload ana's book on Pod B and shut down Pod B: peer-pod close() must
        # also leave Pod A's active container session alive.
        await pod_b.load_owner("ana")
        assert pod_b.find("ana", book_a.id) is not None
        await pod_b.close()

        assert len(runner.sessions_of("ana")) == 1
        active_after_close = await store.find_active("ana", book_a.id)
        assert active_after_close is not None
        assert active_after_close.session_id == live_session
        assert ana_container_id in executor.containers

        # Pod A can keep executing cells in the same kernel without losing state.
        cell_three = book_a.add_cell()
        book_a.set_code(cell_three.id, "value + 2")
        third = await book_a.run(cell_three.id)
        assert third.status == "ok"
    finally:
        await pod_b.close()
        await pod_a.close()
        await runner.close()
