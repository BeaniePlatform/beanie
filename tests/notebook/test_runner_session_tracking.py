"""Feature tests for ContainerSpec engine wiring, busy-cell tracking,
rollback error preservation, login scrubber invariant, and active reader touch()."""

from __future__ import annotations

import asyncio
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from pymongo.uri_parser import parse_uri

from beanie.exceptions import ContainerError
from beanie.notebook._container.engine import (
    DockerExecutor,
    create_arguments,
)
from beanie.notebook._container.executor import Channel
from beanie.notebook._container.fake import FakeExecutor, FakeKernel
from beanie.notebook._container.limits import Limits
from beanie.notebook._container.login import Login, client_uri, parse_login
from beanie.notebook._container.profile import (
    RELAY_SOCKET,
    ContainerSpec,
    build_spec,
    check_spec,
)
from beanie.notebook._container.relay import Relay, Target
from beanie.notebook._container.runner import NamedLogin, Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.notebook._kernel import protocol
from beanie.notebook._kernel.scrub import MASK
from tests.executors.docker_engine_server import (
    EngineState,
    docker_engine_server,
)
from tests.support.notebook_runner import fine_login
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

DIGEST_IMAGE = "beanie-notebook@sha256:" + "a" * 64
PROFILE_HINT = "This is a bug in the runner, not in your settings."


class _NullPanel:
    async def event(self, event: dict[str, Any]) -> None:
        return None


def _sample_spec() -> ContainerSpec:
    return build_spec(
        session="sess-a",
        person="alice",
        runner_id="runner-a",
        image=DIGEST_IMAGE,
        limits=Limits(),
    )


# -- ContainerSpec fields wired into engine & check_spec ----------------------


def test_create_arguments_wires_pid_mode_devices_and_mounts() -> None:
    """create_arguments forwards pid_mode, devices, and mounts to the container engine."""
    spec = _sample_spec()
    args = create_arguments(spec)
    assert "pid_mode" in args
    assert args["pid_mode"] == ""
    assert "devices" in args
    assert args["devices"] == []

    custom = spec.model_copy(
        update={
            "pid": "host",
            "devices": ("/dev/null:/dev/null:r",),
            "mounts": (("/host/data", "/mnt/data"),),
            "relay_socket": "/run/beanie/relay/sess-a.sock",
        }
    )
    custom_args = create_arguments(custom)
    assert custom_args["pid_mode"] == "host"
    assert custom_args["devices"] == ["/dev/null:/dev/null:r"]
    assert custom_args["volumes"]["/host/data"] == {
        "bind": "/mnt/data",
        "mode": "ro",
    }
    assert custom_args["volumes"]["/run/beanie/relay/sess-a.sock"] == {
        "bind": "/run/db/m.sock",
        "mode": "ro",
    }


@pytest.mark.parametrize("bad_stop_timeout", [0, -1])
def test_check_spec_refuses_non_positive_stop_timeout(
    bad_stop_timeout: int,
) -> None:
    """check_spec rejects zero or negative stop_timeout."""
    spec = _sample_spec().model_copy(update={"stop_timeout": bad_stop_timeout})
    with pytest.raises(ContainerError) as exc_info:
        check_spec(spec, require_digest=True)

    error = exc_info.value
    assert error.beanie_code == "profile"
    assert error.beanie_hint == PROFILE_HINT
    assert "stop timeout" in str(error).lower()


async def test_docker_executor_stop_uses_spec_stop_timeout() -> None:
    """DockerExecutor.stop passes the ContainerSpec.stop_timeout recorded at start()."""
    recorded_timeouts: list[int] = []

    class _FakeContainer:
        def __init__(self, registry: dict[str, _FakeContainer]) -> None:
            self.id = "cid-one"
            self.labels: dict[str, str] = {}
            self.attrs = {"State": {"Status": "running"}}
            self._registry = registry

        def start(self) -> None:
            return None

        def stop(self, *, timeout: int = 0) -> None:
            recorded_timeouts.append(timeout)

        def remove(self, *, force: bool = False, v: bool = False) -> None:
            self.attrs = {"State": {"Status": "exited"}}
            self._registry.pop(self.id, None)

    class _FakeContainers:
        def __init__(self) -> None:
            self._live: dict[str, _FakeContainer] = {}

        def create(self, *_a: Any, **_kw: Any) -> _FakeContainer:
            container = _FakeContainer(self._live)
            self._live[container.id] = container
            return container

        def get(self, handle: str) -> _FakeContainer:
            if handle not in self._live:
                import docker.errors

                raise docker.errors.NotFound("gone")
            return self._live[handle]

    class _FakeDockerClient:
        def __init__(self) -> None:
            self.containers = _FakeContainers()

        def close(self) -> None:
            return None

    client = _FakeDockerClient()
    executor = DockerExecutor(client=client)
    spec = _sample_spec().model_copy(update={"stop_timeout": 12})
    try:
        handle = await executor.start(spec)
        await executor.stop(handle)
        assert recorded_timeouts == [12]
    finally:
        await executor.close()


# -- Busy rejection must not clear cell_since of the running cell -------------


class _ScriptedChannel(Channel):
    """In-memory channel that lets tests hold a cell in flight."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.first_cell_sent = asyncio.Event()
        self.closed = False

    async def read_line(self) -> bytes | None:
        return await self.incoming.get()

    async def write_line(self, line: bytes) -> None:
        msg = protocol.decode(line)
        self.sent.append(
            {"method": msg.method, "id": msg.id, "params": msg.params}
        )
        if msg.method == protocol.Method.CELL_RUN:
            self.first_cell_sent.set()

    async def close(self) -> None:
        self.closed = True
        self.incoming.put_nowait(None)


class _ScriptedExecutor(FakeExecutor):
    def __init__(self, channel: _ScriptedChannel) -> None:
        super().__init__(kernel=False)
        self._channel = channel

    async def attach(self, handle: str) -> Channel:
        return self._channel


async def test_busy_rejection_preserves_running_cell_state_and_prevents_idle_reap() -> (
    None
):
    """A busy rejection on a second cell does not clear cell_since or let idle reaper kill the running cell."""
    now = [100.0]
    channel = _ScriptedChannel()
    channel.incoming.put_nowait(
        protocol.encode(protocol.ready()).rstrip(b"\n")
    )
    executor = _ScriptedExecutor(channel)
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
        defaults=Limits(idle_seconds=30.0, cell_seconds=600.0),
        caps=Limits(idle_seconds=30.0, cell_seconds=600.0),
    )
    runner = Runner(executor, config, _NullPanel(), clock=lambda: now[0])
    try:
        started = await runner.start("alice", "nb-one")
        handle = started["session"]

        first_task = asyncio.create_task(
            runner.run(handle, "alice", "cell-first", "slow()")
        )
        await asyncio.wait_for(channel.first_cell_sent.wait(), timeout=2.0)

        assert runner.status(handle, "alice")["running_cell"] is True

        # Second concurrent cell must be rejected as busy
        with pytest.raises(ContainerError) as busy_exc:
            await runner.run(handle, "alice", "cell-second", "1 + 1")
        assert busy_exc.value.beanie_code == "busy"
        assert "running already" in str(busy_exc.value).lower()
        assert busy_exc.value.beanie_hint is not None
        assert "wait" in busy_exc.value.beanie_hint.lower()

        # First cell is STILL running: running_cell must stay True
        assert runner.status(handle, "alice")["running_cell"] is True

        # Advance clock past idle_seconds (30s) while still below cell_seconds (600s)
        now[0] += 35.0
        await runner.maintain_once()

        # Session must NOT have been reaped as idle
        assert runner.table.stopped == []
        assert runner.status(handle, "alice")["state"] == "running"

        # Finish the first cell cleanly
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.notification(
                    protocol.Method.CELL_DONE,
                    {"id": "cell-first", "status": "ok", "outputs": []},
                )
            ).rstrip(b"\n")
        )
        result = await asyncio.wait_for(first_task, timeout=2.0)
        assert result["status"] == "ok"
        assert runner.status(handle, "alice")["running_cell"] is False
    finally:
        await runner.close()


# -- Active output/status reads touch() last_used -----------------------------


async def test_output_and_status_reads_extend_last_used_and_prevent_idle_reap() -> (
    None
):
    """Reading output or checking status calls touch(), extending last_used so active readers are not reaped."""
    now = [100.0]
    executor = FakeExecutor(kernel=True)
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
        defaults=Limits(idle_seconds=30.0, age_seconds=3600.0),
        caps=Limits(idle_seconds=30.0, age_seconds=3600.0),
    )
    runner = Runner(executor, config, _NullPanel(), clock=lambda: now[0])
    try:
        started = await runner.start("alice", "nb-one")
        handle = started["session"]

        # Advance 20s and read output -> should refresh last_used to 120.0
        now[0] = 120.0
        runner.output(handle, "alice", "cell-a", after=0)

        # Advance to 140.0 (40s since start > 30s idle, but only 20s since output read)
        now[0] = 140.0
        await runner.table.reap()
        assert runner.table.stopped == []

        # Checking status at 140.0 also refreshes last_used to 140.0
        info = runner.status(handle, "alice")
        assert info["state"] == "running"
        assert info["idle_left"] == pytest.approx(30.0)

        # Advance to 165.0 (25s since status check < 30s idle) -> still alive
        now[0] = 165.0
        await runner.table.reap()
        assert runner.table.stopped == []

        # Advance to 175.0 (35s since last activity > 30s idle) -> now reaped as idle
        now[0] = 175.0
        await runner.table.reap()
        assert len(runner.table.stopped) == 1
        assert runner.table.stopped[0][1] == "idle"
    finally:
        await runner.close()


# -- Runner rollback error preservation & login scrubber invariant ------------


async def test_runner_start_preserves_original_error_when_rollback_stop_fails() -> (
    None
):
    """When start() fails and rollback stop() also fails, the original startup error is raised."""

    class _FailingAttachAndStopExecutor(FakeExecutor):
        async def attach(self, handle: str) -> Channel:
            raise ContainerError(
                "attach stream broke",
                "engine",
                hint="Restart the engine.",
            )

        async def stop(self, handle: str) -> None:
            raise RuntimeError("engine stop timed out")

    executor = _FailingAttachAndStopExecutor(kernel=False)
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
    )
    runner = Runner(executor, config, _NullPanel())
    try:
        with pytest.raises(ContainerError) as exc_info:
            await runner.start("alice", "nb-one")

        error = exc_info.value
        assert "attach stream broke" in str(error)
        assert "could not be stopped yet" not in str(error)
        assert error.beanie_hint == "Restart the engine."
    finally:
        await runner.close()


def test_runner_init_refuses_config_login_without_login_uri() -> None:
    """Runner refuses config.login without login_uri so credentials are never sent unscrubbed."""
    executor = FakeExecutor(kernel=True)
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
        login=Login(
            hosts=(("db.example.invalid", 27017),),
            username="reader",
            password="secret",
        ),
    )
    with pytest.raises(ContainerError) as exc_info:
        Runner(executor, config, _NullPanel(), login_uri=None)

    error = exc_info.value
    assert error.beanie_code == "login"
    assert "login_uri" in str(error).lower()
    assert error.beanie_hint is not None
    assert "login_uri" in error.beanie_hint.lower()


async def test_docker_executor_engine_init_is_thread_safe() -> None:
    """Concurrent threads calling _engine() share a single lazily created DockerClient."""
    state = EngineState(images={DIGEST_IMAGE: []})
    with docker_engine_server(state) as socket_url:
        executor = DockerExecutor(socket=socket_url)
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = [pool.submit(executor._engine) for _ in range(8)]
                clients = [f.result() for f in futures]
            assert len({id(c) for c in clients}) == 1
        finally:
            await executor.close()


async def test_relay_logs_refusal_reason_and_isolates_last_error_per_session(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Relay summary logs include refusal_reason and keep connect errors isolated per session."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    # Open a real target server on an ephemeral port so session A can connect
    # and hit per_session=1 ("too many"), then close it so session B records a connect error.
    async def hold(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await reader.read(16)
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    relay = Relay(
        Target(hosts=(("127.0.0.1", port),)),
        directory=tmp_path / "relay",
        per_session=1,
        total=4,
        min_share=1,
        max_sessions=2,
        summary_seconds=0.0,
    )
    w1: asyncio.StreamWriter | None = None
    w2: asyncio.StreamWriter | None = None
    w3: asyncio.StreamWriter | None = None
    try:
        assert not hasattr(relay, "last_error")
        sock_a = await relay.open("sess-a", "alice")
        sock_b = await relay.open("sess-b", "bob")

        with caplog.at_level(logging.INFO, logger="beanie.notebook.relay"):
            # Session A opens 1 active connection, then a 2nd is refused as "too many"
            _r1, w1 = await asyncio.open_unix_connection(str(sock_a))
            await asyncio.sleep(0.05)
            _r2, w2 = await asyncio.open_unix_connection(str(sock_a))
            await asyncio.sleep(0.05)

            # Close session A's connections and shut down target server so session B fails to connect
            w1.close()
            await w1.wait_closed()
            w1 = None
            w2.close()
            await w2.wait_closed()
            w2 = None
            server.close()
            await server.wait_closed()
            _r3, w3 = await asyncio.open_unix_connection(str(sock_b))
            await asyncio.sleep(0.05)

            await relay.close("sess-a")
            await relay.close("sess-b")

        records = [r.getMessage() for r in caplog.records]
        sess_a_lines = [m for m in records if "session=sess-a" in m]
        sess_b_lines = [m for m in records if "session=sess-b" in m]

        assert any("refusal_reason=too many" in m for m in sess_a_lines), (
            sess_a_lines
        )
        assert any(
            "failed=1" in m and "ConnectionRefusedError" in m
            for m in sess_b_lines
        ), sess_b_lines
        # Session A must never inherit Session B's connection error
        assert all("ConnectionRefusedError" not in m for m in sess_a_lines), (
            sess_a_lines
        )
    finally:
        for w in (w1, w2, w3):
            if w is not None:
                w.close()
        await relay.close_all()
        server.close()
        await server.wait_closed()


async def test_relay_multihost_fallback_does_not_leak_task_errors(
    tmp_path: Path,
) -> None:
    """When host 1 fails and host 2 succeeds, Relay._task_errors retains no leaked entries."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    # Reserve a closed port for host 1 and a live echo server on host 2
    dead_server = await asyncio.start_server(
        lambda _r, w: w.close(), "127.0.0.1", 0
    )
    dead_port = dead_server.sockets[0].getsockname()[1]
    dead_server.close()
    await dead_server.wait_closed()

    async def echo(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            data = await reader.read(16)
            writer.write(data)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    live_server = await asyncio.start_server(echo, "127.0.0.1", 0)
    live_port = live_server.sockets[0].getsockname()[1]

    relay = Relay(
        Target(hosts=(("127.0.0.1", dead_port), ("127.0.0.1", live_port))),
        directory=tmp_path / "relay-multi",
        per_session=4,
        total=4,
        min_share=1,
        max_sessions=2,
    )
    writer: asyncio.StreamWriter | None = None
    try:
        sock = await relay.open("sess-multi", "alice")
        reader, writer = await asyncio.open_unix_connection(str(sock))
        writer.write(b"ping")
        await writer.drain()
        reply = await asyncio.wait_for(reader.read(4), timeout=2.0)
        assert reply == b"ping"
        writer.close()
        await writer.wait_closed()
        writer = None
        await relay.close("sess-multi")
        assert relay._task_errors == {}
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await relay.close_all()
        live_server.close()
        await live_server.wait_closed()


async def test_session_table_enforces_per_person_total_and_age_limits() -> (
    None
):
    """SessionTable enforces per_person, total containers, and age_seconds reap."""
    now = [100.0]
    executor = FakeExecutor(kernel=True)
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
        defaults=Limits(
            per_person=1, total=1, age_seconds=20.0, idle_seconds=300.0
        ),
        caps=Limits(
            per_person=1, total=1, age_seconds=20.0, idle_seconds=300.0
        ),
    )
    runner = Runner(executor, config, _NullPanel(), clock=lambda: now[0])
    try:
        started = await runner.start("alice", "nb-one")
        session_id = started["session"]

        with pytest.raises(ContainerError) as per_person_exc:
            await runner.start("alice", "nb-two")
        assert per_person_exc.value.beanie_code == "limit"
        assert "most allowed" in str(per_person_exc.value)
        assert per_person_exc.value.beanie_hint is not None
        assert (
            "stop another notebook" in per_person_exc.value.beanie_hint.lower()
        )

        with pytest.raises(ContainerError) as total_exc:
            await runner.start("bob", "nb-bob")
        assert total_exc.value.beanie_code == "limit"
        assert "all its containers in use" in str(total_exc.value)
        assert total_exc.value.beanie_hint is not None
        assert "total" in total_exc.value.beanie_hint.lower()

        now[0] += 25.0
        await runner.table.reap()
        assert runner.table.stopped == [(session_id, "age")]
    finally:
        await runner.close()


# -- Container relay socket URI, mount parity, scrubber, and lease docs -------


class _RecordingRelay:
    """Minimal RelayLike that records opened host socket paths without opening sockets."""

    def __init__(self, relay_dir: str) -> None:
        self._relay_dir = relay_dir
        self.opened: list[tuple[str, str]] = []
        self.closed: list[str] = []

    async def open(self, session_id: str, person: str) -> Path:
        await asyncio.sleep(0)
        self.opened.append((session_id, person))
        return Path(self._relay_dir) / f"{session_id}.sock"

    async def close(self, session_id: str) -> None:
        await asyncio.sleep(0)
        self.closed.append(session_id)

    async def close_all(self) -> None:
        await asyncio.sleep(0)


async def test_runner_sends_container_relay_socket_uri_matching_mount_target() -> (
    None
):
    """Runner sends the container mount path (/run/db/m.sock) in session.login,
    matching the volume bind target while the host relay stays on the host path."""
    relay_dir = "/run/beanie/relay"
    scheme = "mongo" + "db"
    default_uri = f"{scheme}://reader:secretpass@db.example.invalid/app"
    named_uri = f"{scheme}://sales:salespass@db.example.invalid/sales"
    default_login = parse_login(default_uri)
    named_login = parse_login(named_uri)

    executor = FakeExecutor(kernel=True)
    default_relay = _RecordingRelay(relay_dir)
    named_relay = _RecordingRelay(relay_dir)
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
        relay_directory=relay_dir,
        login=default_login,
    )
    runner = Runner(
        executor,
        config,
        _NullPanel(),
        relay=default_relay,
        login_uri=default_uri,
        login_check=fine_login,
        logins={
            "sales": NamedLogin(
                uri=named_uri,
                login=named_login,
                relay=named_relay,
            )
        },
    )
    try:
        for person, notebook, login_name, expected_login, spec_index in (
            ("alice", "nb-default", None, default_login, 0),
            ("bob", "nb-sales", "sales", named_login, 1),
        ):
            started = await runner.start(person, notebook, login=login_name)
            session_id = started["session"]
            spec = executor.specs[spec_index]
            host_socket = runner.table.relay_socket(session_id)
            assert host_socket is not None
            assert host_socket == f"{relay_dir}/{session_id}.sock"
            assert spec.relay_socket == host_socket

            # Engine bind mount maps the host relay socket to RELAY_SOCKET (/run/db/m.sock).
            args = create_arguments(spec)
            mount = args["volumes"][host_socket]
            assert mount == {"bind": RELAY_SOCKET, "mode": "ro"}
            assert RELAY_SOCKET == "/run/db/m.sock"

            # Kernel must receive the container mount path URI, never the host socket path.
            handle = runner.table.find(session_id, person)
            assert handle is not None
            kernel = executor.kernels[handle.handle]
            login_msgs = [
                msg
                for msg in kernel.seen
                if msg.method == protocol.Method.SESSION_LOGIN
            ]
            assert len(login_msgs) == 1
            sent_uri = str(login_msgs[0].params["uri"])
            expected_uri = client_uri(expected_login, session_id, RELAY_SOCKET)
            assert sent_uri == expected_uri
            assert quote(RELAY_SOCKET, safe="") in sent_uri
            assert relay_dir not in sent_uri
            assert quote(host_socket, safe="") not in sent_uri
            assert f"{session_id}.sock" not in sent_uri

            parsed = parse_uri(sent_uri, warn=False)
            assert parsed["nodelist"] == [(mount["bind"], None)]
    finally:
        await runner.close()


async def test_runner_scrubber_masks_container_login_uri_and_host_relay_socket() -> (
    None
):
    """Bridge scrubber masks the container login URI (even with a short password),
    the operator URI, and the host relay socket path for both default and named logins."""
    relay_dir = "/run/beanie/relay"
    scheme = "mongo" + "db"
    # Short passwords (< MIN_ALONE=4) ensure password-only scrubbing cannot mask
    # the container URI unless the container URI itself is in the scrubber.
    default_uri = f"{scheme}://reader:pw@db.example.invalid/app"
    named_uri = f"{scheme}://sales:s1@db.example.invalid/sales"
    default_login = parse_login(default_uri)
    named_login = parse_login(named_uri)

    executor = FakeExecutor(kernel=True)
    default_relay = _RecordingRelay(relay_dir)
    named_relay = _RecordingRelay(relay_dir)
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
        relay_directory=relay_dir,
        login=default_login,
    )
    runner = Runner(
        executor,
        config,
        _NullPanel(),
        relay=default_relay,
        login_uri=default_uri,
        login_check=fine_login,
        logins={
            "sales": NamedLogin(
                uri=named_uri,
                login=named_login,
                relay=named_relay,
            )
        },
    )
    try:
        for (
            person,
            notebook,
            login_name,
            operator_uri,
            parsed_login,
            pw_marker,
        ) in (
            (
                "alice",
                "nb-scrub-default",
                None,
                default_uri,
                default_login,
                "pw@",
            ),
            ("bob", "nb-scrub-named", "sales", named_uri, named_login, "s1@"),
        ):
            started = await runner.start(person, notebook, login=login_name)
            session_id = started["session"]
            host_socket = runner.table.relay_socket(session_id)
            assert host_socket is not None
            container_uri = client_uri(parsed_login, session_id, RELAY_SOCKET)

            session = runner.table.find(session_id, person)
            assert session is not None
            kernel = executor.kernels[session.handle]

            def leak_secrets(
                fake_kernel: FakeKernel,
                msg: protocol.Message,
                *,
                c_uri: str = container_uri,
                o_uri: str = operator_uri,
                h_sock: str = host_socket,
            ) -> None:
                fake_kernel.done(
                    str(msg.params["id"]),
                    outputs=[
                        {"type": "text", "text": c_uri},
                        {"type": "text", "text": o_uri},
                        {"type": "text", "text": f"host socket: {h_sock}"},
                    ],
                    kernel=msg.params.get("kernel"),
                )

            kernel.program = leak_secrets
            result = await runner.run(session_id, person, "c1", "leak")
            assert result["status"] == "ok"
            texts = [item["text"] for item in result["outputs"]]
            assert texts[0] == MASK
            assert texts[1] == MASK
            assert texts[2] == f"host socket: {MASK}"
            for text in texts:
                assert pw_marker not in text
                assert relay_dir not in text
                assert quote(RELAY_SOCKET, safe="") not in text
    finally:
        await runner.close()


def test_container_docs_state_runner_stops_container_not_ends_by_itself() -> (
    None
):
    """The 'What the container is allowed to do' section states that the runner
    stops the container (and requires the runner to enforce lease expiry), rather
    than claiming the container ends by itself."""
    docs_path = (
        REPOSITORY / "docs" / "batteries" / "admin-notebook-container.md"
    )
    text = docs_path.read_text(encoding="utf-8")
    assert "ends by itself" not in text.lower()

    heading = "## What the container is allowed to do"
    assert heading in text
    section = text.split(heading, 1)[1].split("\n## ", 1)[0]
    lowered = section.lower()
    assert "ends by itself" not in lowered
    assert "stops automatically" not in lowered
    assert "ends automatically" not in lowered
    assert "the runner stops the container" in lowered
    assert "30 seconds" in section
    assert "not inside the container" in lowered
    assert "when the runner restarts" in lowered
