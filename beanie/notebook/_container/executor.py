"""
The interface of an executor: what the runner needs from a container engine.

A plugin (Docker and rootless Podman through the Docker compatible API, the
fake one of the tests, Kubernetes later) implements these five calls and
nothing else. The runner builds the profile; a plugin only carries it out.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from beanie.notebook._container.profile import ContainerSpec


@dataclass(frozen=True)
class ContainerInfo:
    id: str
    labels: dict[str, str] = field(default_factory=dict)
    state: str = "running"  # running, exited or gone


class Channel(ABC):
    """The pipe of one container: lines in, lines out."""

    @abstractmethod
    async def read_line(self) -> bytes | None:
        """One line from the container, without the newline; `None` at the end."""

    @abstractmethod
    async def write_line(self, line: bytes) -> None:
        """One line to the container (the newline is added)."""

    @abstractmethod
    async def close(self) -> None:
        """Let go of the pipe (the container is not stopped)."""


class Executor(ABC):
    @abstractmethod
    async def start(self, spec: ContainerSpec) -> str:
        """Make and start the container; return its handle."""

    @abstractmethod
    async def stop(self, handle: str) -> None:
        """Stop and remove the container; quiet if it is gone already."""

    @abstractmethod
    async def status(self, handle: str) -> ContainerInfo:
        """The state of a container; `gone` if the engine does not know it."""

    @abstractmethod
    async def list_labeled(
        self, label: str, value: str
    ) -> list[ContainerInfo]:
        """Every container (in any state) that has the label with the value."""

    @abstractmethod
    async def attach(self, handle: str) -> Channel:
        """The pipe of a running container."""
