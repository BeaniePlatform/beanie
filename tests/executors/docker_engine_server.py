"""Real local HTTP server speaking the Docker Engine REST API on a free port.

Used by executor tests to drive the real `docker` SDK via `--engine-socket`
without mocks or monkeypatching.
"""

from __future__ import annotations

import contextlib
import json
import struct
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlsplit

from tests.support.servers import FREE_PORT, LOCALHOST


def _docker_stream(payload: bytes) -> bytes:
    """Wrap raw stdout bytes in Docker's multiplexed raw-stream framing."""
    if not payload:
        return b""
    return struct.pack(">BxxxI", 1, len(payload)) + payload


@dataclass
class EngineState:
    """Configurable behavior and recorded requests of the local Docker server."""

    images: dict[str, list[str]] = field(default_factory=dict)
    image_error_status: int | None = None
    image_error_message: str = "socket hang up"
    missing_message: str = "No such image"
    ping_status: int = 200
    wait_status: int = 200
    wait_exit_code: int = 0
    wait_error_message: str = "the engine went away"
    wait_block: threading.Event | None = None
    logs_factory: Callable[[dict[str, Any]], bytes] | None = None
    run_callback: Callable[[dict[str, Any]], tuple[int, bytes]] | None = None
    start_error_for_entrypoint: dict[str, tuple[int, str]] = field(
        default_factory=dict
    )

    created_configs: list[dict[str, Any]] = field(default_factory=list)
    killed_containers: list[str] = field(default_factory=list)
    removed_containers: list[str] = field(default_factory=list)
    removed_query_strings: list[str] = field(default_factory=list)
    _last_run: tuple[int, bytes] | None = None


@contextmanager
def docker_engine_server(state: EngineState) -> Iterator[str]:
    """Start a real HTTP server on 127.0.0.1:0 implementing Docker API routes."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def _send(
            self,
            status: int,
            body: dict[str, Any] | list[Any] | str | bytes,
            content_type: str = "application/json",
        ) -> None:
            if isinstance(body, dict | list):
                raw = json.dumps(body).encode("utf-8")
            elif isinstance(body, str):
                raw = body.encode("utf-8")
            else:
                raw = body
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path.endswith("/version"):
                self._send(200, {"ApiVersion": "1.45"})
                return
            if path.endswith("/_ping"):
                if state.ping_status == 200:
                    self._send(200, "OK", "text/plain")
                else:
                    self._send(
                        state.ping_status,
                        {"message": "engine ping failed"},
                    )
                return
            if "/images/" in path and path.endswith("/json"):
                if state.image_error_status is not None:
                    self._send(
                        state.image_error_status,
                        {"message": state.image_error_message},
                    )
                    return
                after = path.split("/images/", 1)[1]
                reference = unquote(after[: -len("/json")])
                if reference in state.images:
                    self._send(
                        200,
                        {
                            "Id": "sha256:local-image",
                            "Config": {"Env": list(state.images[reference])},
                        },
                    )
                    return
                self._send(404, {"message": state.missing_message})
                return
            if "/containers/" in path and path.endswith("/json"):
                cid = path.split("/containers/", 1)[1].split("/", 1)[0]
                self._send(
                    200,
                    {"Id": cid, "Config": {"Tty": False}},
                )
                return
            if "/containers/" in path and path.endswith("/logs"):
                if state._last_run is not None:
                    raw_logs = state._last_run[1]
                elif state.logs_factory is not None and state.created_configs:
                    raw_logs = state.logs_factory(state.created_configs[-1])
                else:
                    raw_logs = b""
                self._send(
                    200,
                    _docker_stream(raw_logs),
                    "application/vnd.docker.raw-stream",
                )
                return
            self._send(404, {"message": f"unknown route {path}"})

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length else b""
            if path.endswith("/containers/create"):
                config = json.loads(raw_body.decode("utf-8"))
                state.created_configs.append(config)
                state._last_run = None
                cid = (
                    "local-container"
                    if len(state.created_configs) == 1
                    else f"local-container-{len(state.created_configs)}"
                )
                self._send(201, {"Id": cid, "Warnings": []})
                return
            if path.endswith("/start"):
                if state.created_configs:
                    entrypoint = state.created_configs[-1].get("Entrypoint")
                    binary = (
                        entrypoint[0]
                        if isinstance(entrypoint, list) and entrypoint
                        else ""
                    )
                    if binary in state.start_error_for_entrypoint:
                        status, message = state.start_error_for_entrypoint[
                            binary
                        ]
                        self._send(status, {"message": message})
                        return
                if state.run_callback is not None and state.created_configs:
                    state._last_run = state.run_callback(
                        state.created_configs[-1]
                    )
                self._send(204, b"")
                return
            if path.endswith("/wait"):
                if state.wait_block is not None:
                    state.wait_block.wait(timeout=10.0)
                if state.wait_status != 200:
                    self._send(
                        state.wait_status,
                        {"message": state.wait_error_message},
                    )
                    return
                code = (
                    state._last_run[0]
                    if state._last_run is not None
                    else state.wait_exit_code
                )
                self._send(200, {"StatusCode": code})
                return
            if path.endswith("/kill"):
                state.killed_containers.append("local-container")
                if state.wait_block is not None:
                    state.wait_block.set()
                self._send(204, b"")
                return
            self._send(404, {"message": f"unknown route {path}"})

        def do_DELETE(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path
            if "/containers/" in path:
                cid = path.split("/containers/", 1)[1].split("/", 1)[0]
                state.removed_containers.append(cid)
                state.removed_query_strings.append(parsed.query)
                self._send(204, b"")
                return
            self._send(404, {"message": f"unknown route {path}"})

    server = ThreadingHTTPServer((LOCALHOST, FREE_PORT), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{LOCALHOST}:{port}"
    finally:
        if state.wait_block is not None:
            state.wait_block.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
