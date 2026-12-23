"""An executor that makes no container: for tests of the runner and the panel."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from beanie.exceptions import ContainerError
from beanie.notebook._container.executor import (
    Channel,
    ContainerInfo,
    Executor,
)
from beanie.notebook._container.profile import ContainerSpec
from beanie.notebook._kernel import protocol


@dataclass
class _Box:
    labels: dict[str, str]
    state: str = "running"
    to_container: list[bytes] = field(default_factory=list)
    on_line: Callable[[bytes], None] | None = None
    from_container: asyncio.Queue[bytes | None] = field(
        default_factory=asyncio.Queue
    )


class _FakeChannel(Channel):
    def __init__(self, box: _Box) -> None:
        self._box = box

    async def read_line(self) -> bytes | None:
        return await self._box.from_container.get()

    async def write_line(self, line: bytes) -> None:
        self._box.to_container.append(line)
        if self._box.on_line is not None:
            self._box.on_line(line)

    async def close(self) -> None:
        return None


class FakeKernel:
    """A kernel that lives in the test: says ready, answers cell.run, and runs
    `program(kernel, message)` for each cell (the default shows the code)."""

    def __init__(self, executor: FakeExecutor, handle: str) -> None:
        self.executor = executor
        self.handle = handle
        self.seen: list[protocol.Message] = []
        self.program: Callable[[FakeKernel, protocol.Message], None] = _echo
        # called with the answer to a data call the program made
        self.on_answer: (
            Callable[[FakeKernel, protocol.Message], None] | None
        ) = None
        executor.script(handle, self._line)
        self.say(protocol.ready())

    def say(self, message: dict[str, Any]) -> None:
        line = protocol.encode(message).rstrip(b"\n")
        self.executor.feed(self.handle, line)

    def done(
        self,
        cell: str,
        status: str = "ok",
        outputs: list[dict[str, Any]] | None = None,
        error: dict[str, Any] | None = None,
        kernel: str | None = None,
    ) -> None:
        params: dict[str, Any] = {
            "id": cell,
            "status": status,
            "outputs": outputs or [],
            "error": error,
        }
        if kernel is not None:
            params["kernel"] = kernel  # the supervisor names a kernel
        self.say(protocol.notification(protocol.Method.CELL_DONE, params))

    def _line(self, line: bytes) -> None:
        message = protocol.decode(line)
        self.seen.append(message)
        if message.method == protocol.Method.CELL_RUN:
            if message.id is None:
                return
            self.say(protocol.response(message.id, {"started": True}))
            self.program(self, message)
        elif message.kind in ("response", "error") and self.on_answer:
            self.on_answer(self, message)
        elif message.method == protocol.Method.SESSION_EXIT:
            self.executor.kill(self.handle)


def _echo(kernel: FakeKernel, message: protocol.Message) -> None:
    kernel.done(
        str(message.params["id"]),
        outputs=[{"type": "text", "text": str(message.params["code"])}],
        kernel=message.params.get("kernel"),
    )


class FakeExecutor(Executor):
    def __init__(self, *, kernel: bool = False) -> None:
        self.with_kernel = kernel
        self.kernels: dict[str, FakeKernel] = {}
        self.containers: dict[str, _Box] = {}
        self.specs: list[ContainerSpec] = []
        self.fail_next_start: str | None = None
        # how many more calls of a kind fail with an engine error:
        # "status", "stop" or "list" (for the tests of the control loop)
        self.fail: dict[str, int] = {}
        self._count = 0

    def _new(self, labels: dict[str, str]) -> str:
        self._count += 1
        handle = f"fake-{self._count}"
        self.containers[handle] = _Box(dict(labels))
        return handle

    async def start(self, spec: ContainerSpec) -> str:
        if self.fail_next_start is not None:
            message, self.fail_next_start = self.fail_next_start, None
            raise ContainerError(
                f"the engine refused to start the container: {message}",
                "engine",
                hint="Read the text and fix the engine or the profile.",
            )
        self.specs.append(spec)
        handle = self._new(spec.labels)
        if self.with_kernel:
            self.kernels[handle] = FakeKernel(self, handle)
        return handle

    def _maybe_fail(self, kind: str) -> None:
        if self.fail.get(kind, 0) > 0:
            self.fail[kind] -= 1
            raise ContainerError(
                f"the engine failed on {kind}",
                "engine",
                hint="Read the text and fix the engine.",
            )

    async def stop(self, handle: str) -> None:
        self._maybe_fail("stop")
        box = self.containers.pop(handle, None)
        if box is not None:
            box.state = "gone"
            box.from_container.put_nowait(None)

    async def status(self, handle: str) -> ContainerInfo:
        self._maybe_fail("status")
        box = self.containers.get(handle)
        if box is None:
            return ContainerInfo(handle, {}, "gone")
        return ContainerInfo(handle, dict(box.labels), box.state)

    async def list_labeled(
        self, label: str, value: str
    ) -> list[ContainerInfo]:
        self._maybe_fail("list")
        return [
            ContainerInfo(handle, dict(box.labels), box.state)
            for handle, box in self.containers.items()
            if box.labels.get(label) == value
        ]

    async def attach(self, handle: str) -> Channel:
        box = self.containers.get(handle)
        if box is None:
            raise ContainerError(
                "the container is gone",
                "engine",
                hint="Start the notebook again.",
            )
        return _FakeChannel(box)

    # -- helpers for tests ------------------------------------------------

    def add_orphan(self, *, runner: str, session: str) -> str:
        """A notebook container that no session table knows."""
        return self._new(
            {
                "beanie.notebook": "1",
                "beanie.runner": runner,
                "beanie.session": session,
            }
        )

    def add_plain(self) -> str:
        """A container of somebody else (no notebook label)."""
        return self._new({"app": "other"})

    def kill(self, handle: str) -> None:
        """The container ends by itself (crash, OOM kill)."""
        box = self.containers[handle]
        box.state = "exited"
        box.from_container.put_nowait(None)

    def script(self, handle: str, on_line: Callable[[bytes], None]) -> None:
        """Call `on_line` with every line the runner writes to the container."""
        self.containers[handle].on_line = on_line

    def written(self, handle: str) -> list[bytes]:
        return self.containers[handle].to_container

    def feed(self, handle: str, line: bytes) -> None:
        self.containers[handle].from_container.put_nowait(line)
