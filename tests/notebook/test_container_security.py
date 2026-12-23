"""Feature tests for notebook container security invariants: relay socket path
confinement, relay close during in-flight connect, bearer token matching,
runner cell timeout validation, and private socket directory symlink refusal."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import httpx2
import pytest

from beanie.exceptions import ContainerError
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.http import build_app
from beanie.notebook._container.limits import Limits
from beanie.notebook._container.paths import private_directory_problem
from beanie.notebook._container.profile import (
    ContainerSpec,
    build_spec,
    check_spec,
)
from beanie.notebook._container.relay import Relay, Target
from beanie.notebook._container.runner import Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.notebook._container.token import bearer_matches

pytestmark = pytest.mark.feature

DIGEST_IMAGE = "beanie-notebook@sha256:" + "a" * 64
PROFILE_HINT = "This is a bug in the runner, not in your settings."
UPDATE_HINT = "Update the panel and the runner to the same version of beanie."


def _sample_spec(
    *,
    session: str = "sess1",
    relay_socket: str | None = None,
) -> ContainerSpec:
    return build_spec(
        session=session,
        person="alice",
        runner_id="runner-a",
        image=DIGEST_IMAGE,
        limits=Limits(),
        relay_socket=relay_socket,
    )


@pytest.mark.parametrize(
    "session_label,socket_path",
    [
        ("/var/run/docker", "/var/run/docker.sock"),
        ("sub/nested", "/run/beanie/relay/sub/nested.sock"),
    ],
)
def test_check_spec_refuses_relay_socket_escape_via_session_label(
    session_label: str,
    socket_path: str,
) -> None:
    """A valid session socket passes check_spec, while crafted session labels cannot escape relay_directory."""
    valid_spec = _sample_spec(
        session="sess1",
        relay_socket="/run/beanie/relay/sess1.sock",
    )
    check_spec(
        valid_spec,
        require_digest=True,
        relay_directory="/run/beanie/relay",
    )

    traversal_spec = _sample_spec(
        session="../escape",
        relay_socket="/run/beanie/escape.sock",
    )
    with pytest.raises(ContainerError) as traversal_exc:
        check_spec(
            traversal_spec,
            require_digest=True,
            relay_directory="/run/beanie/relay",
        )
    assert traversal_exc.value.beanie_code == "profile"
    assert traversal_exc.value.beanie_hint == PROFILE_HINT

    spec = _sample_spec(
        session=session_label,
        relay_socket=socket_path,
    )

    with pytest.raises(ContainerError) as exc_info:
        check_spec(
            spec,
            require_digest=True,
            relay_directory="/run/beanie/relay",
        )

    error = exc_info.value
    assert error.beanie_code == "profile"
    assert error.beanie_hint == PROFILE_HINT
    assert "the container profile breaks the rules:" in str(error)
    assert "the relay folder" in str(error)


class _SlowConnectRelay(Relay):
    """Real Relay subclass that pauses connect() on an Event to reproduce close races."""

    def __init__(
        self,
        target: Target,
        directory: Path,
        *,
        connecting: asyncio.Event,
        allow_connect: asyncio.Event,
    ) -> None:
        super().__init__(target, directory=directory)
        self._connecting = connecting
        self._allow_connect = allow_connect

    async def connect(
        self,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        self._connecting.set()
        await self._allow_connect.wait()
        return await super().connect()


async def test_relay_close_cancels_inflight_connect_and_opens_no_target(
    tmp_path: Path,
) -> None:
    """Closing a relay session while connect() is in flight cancels it and never opens the target."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    accepted: list[int] = []

    async def on_target_connect(
        _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        accepted.append(1)
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(on_target_connect, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    connecting = asyncio.Event()
    allow_connect = asyncio.Event()
    relay_dir = tmp_path / "relay"
    relay = _SlowConnectRelay(
        Target(hosts=(("127.0.0.1", port),)),
        directory=relay_dir,
        connecting=connecting,
        allow_connect=allow_connect,
    )
    client_writer: asyncio.StreamWriter | None = None
    try:
        sock_path = await relay.open("sess1", "alice")
        _reader, client_writer = await asyncio.open_unix_connection(
            str(sock_path)
        )
        await asyncio.wait_for(connecting.wait(), timeout=2.0)

        stats = await asyncio.wait_for(relay.close("sess1"), timeout=2.0)
        allow_connect.set()
        await asyncio.sleep(0.05)

        assert stats is not None
        assert stats.opened == 0
        assert accepted == []
        assert relay.active == 0
    finally:
        allow_connect.set()
        if client_writer is not None:
            client_writer.close()
            await client_writer.wait_closed()
        await relay.close_all()
        server.close()
        await server.wait_closed()


def test_bearer_matches_refuses_empty_secret() -> None:
    """An empty configured secret must never authenticate a Bearer header."""
    assert bearer_matches("", b"") is False
    assert bearer_matches("Bearer ", b"secret-token") is False
    assert bearer_matches("Bearer anything", b"") is False
    assert bearer_matches("Bearer secret-token", b"secret-token") is True
    assert bearer_matches("Basic secret-token", b"secret-token") is False
    assert bearer_matches("Bearer ", b"") is False


class _NullPanel:
    """In-memory PanelEvents sink for runner HTTP tests."""

    async def event(self, event: dict[str, Any]) -> None:
        return None


@pytest.mark.parametrize(
    "bad_timeout",
    [True, False, 0, -1, -0.5, "5"],
)
async def test_runner_http_cells_refuses_invalid_timeout(
    bad_timeout: Any,
) -> None:
    """POST /sessions/{id}/cells refuses boolean, zero, negative, and non-numeric timeouts."""
    token = "test-runner-token-value-1234567890"
    executor = FakeExecutor(kernel=True)
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
    )
    runner = Runner(executor, config, _NullPanel())
    app = build_app(runner, token)
    headers = {"Authorization": f"Bearer {token}"}

    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://runner",
        ) as client:
            started = await client.post(
                "/sessions",
                json={"person": "alice", "notebook": "nb-1"},
                headers=headers,
            )
            assert started.status_code == 201
            session_id = started.json()["session"]

            for cell_id, payload in (
                (
                    "c-omit",
                    {"person": "alice", "cell": "c-omit", "code": "1 + 1"},
                ),
                (
                    "c-none",
                    {
                        "person": "alice",
                        "cell": "c-none",
                        "code": "1 + 1",
                        "timeout": None,
                    },
                ),
                (
                    "c-int",
                    {
                        "person": "alice",
                        "cell": "c-int",
                        "code": "1 + 1",
                        "timeout": 5,
                    },
                ),
                (
                    "c-float",
                    {
                        "person": "alice",
                        "cell": "c-float",
                        "code": "1 + 1",
                        "timeout": 0.5,
                    },
                ),
            ):
                ok = await client.post(
                    f"/sessions/{session_id}/cells",
                    json=payload,
                    headers=headers,
                )
                assert ok.status_code == 200, f"{cell_id} should succeed"
                assert ok.json()["status"] == "ok"

            response = await client.post(
                f"/sessions/{session_id}/cells",
                json={
                    "person": "alice",
                    "cell": "c1",
                    "code": "1 + 1",
                    "timeout": bad_timeout,
                },
                headers=headers,
            )

        assert response.status_code == 400
        body = response.json()
        assert body["error"]["code"] == "request"
        assert (
            body["error"]["message"] == "timeout must be a number above zero"
        )
        assert body["error"]["hint"] == UPDATE_HINT
    finally:
        await runner.close()


def test_private_directory_problem_refuses_symlink_folder(
    tmp_path: Path,
) -> None:
    """A symlinked socket directory is refused even when its target is 0o700 and owned by this user."""
    if sys.platform == "win32":
        pytest.skip("requires Unix directory modes and symlinks")

    real_dir = tmp_path / "real-socket-dir"
    real_dir.mkdir(mode=0o700)
    os.chmod(real_dir, 0o700)
    assert private_directory_problem(str(real_dir / "runner.sock")) is None

    wide_dir = tmp_path / "wide-socket-dir"
    wide_dir.mkdir(mode=0o755)
    os.chmod(wide_dir, 0o755)
    wide_problem = private_directory_problem(str(wide_dir / "runner.sock"))
    assert wide_problem is not None
    assert "other users" in wide_problem

    link_dir = tmp_path / "link-socket-dir"
    link_dir.symlink_to(real_dir)

    problem = private_directory_problem(str(link_dir / "runner.sock"))
    assert problem is not None
    assert "link" in problem.lower()
