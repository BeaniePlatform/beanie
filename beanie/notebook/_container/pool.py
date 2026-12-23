"""
Several notebook runners behind one client.

The panel gives the pool a client for each runner. A person always goes to
the same runner (`pick_runner`, a stable choice by the name of the person), so
the container of a person is found on one host. A runner that is down stops
only its own people: the error names the runner. Taking a runner out of the
list moves only its people; adding one takes people only for itself.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from beanie.exceptions import AdminSettingsError, ContainerError


def _weight(person: str, address: str) -> bytes:
    return hashlib.sha256(f"{address}\0{person}".encode()).digest()


def pick_runner(person: str, addresses: Sequence[str]) -> str:
    """The runner of a person: the address with the highest hash of the pair
    (rendezvous hashing), so the order of the list does not matter and a
    change of the list moves only the people it has to move."""
    if not addresses:
        raise AdminSettingsError(
            "a pick needs at least one runner address",
            hint="Give notebook_runner or notebook_runners at least one address.",
        )
    return max(addresses, key=lambda address: _weight(person, address))


class RunnerPool:
    """The calls of `RunnerClient`, sent to the runner of the person."""

    def __init__(self, clients: Mapping[str, Any]) -> None:
        if not clients:
            raise AdminSettingsError(
                "a pool needs at least one runner",
                hint="Give notebook_runner or notebook_runners at least one address.",
            )
        self._clients = dict(clients)

    @property
    def addresses(self) -> list[str]:
        return list(self._clients)

    def address_of(self, person: str) -> str:
        return pick_runner(person, self.addresses)

    async def _on(self, person: str, name: str, *args: Any, **kw: Any) -> Any:
        address = self.address_of(person)
        try:
            return await getattr(self._clients[address], name)(*args, **kw)
        except ContainerError as error:
            raise self._named(address, error) from error

    def _named(self, address: str, error: ContainerError) -> ContainerError:
        """The same error, with the runner in its text when there are several
        (one runner is the whole story, so its text stays as it is)."""
        if len(self._clients) == 1:
            return error
        named = ContainerError(
            f"runner {address}: {error}",
            error.beanie_code or "runner",
            hint=error.beanie_hint,
        )
        return named

    async def start(self, person: str, notebook: str, **kw: Any) -> Any:
        return await self._on(person, "start", person, notebook, **kw)

    async def listing(self, person: str) -> Any:
        return await self._on(person, "listing", person)

    async def sessions(self, person: str) -> Any:
        return await self._on(person, "sessions", person)

    async def status(self, session: str, person: str) -> Any:
        return await self._on(person, "status", session, person)

    async def stop(self, session: str, person: str, *args: Any) -> Any:
        return await self._on(person, "stop", session, person, *args)

    async def renew(self, session: str, person: str) -> Any:
        return await self._on(person, "renew", session, person)

    async def run(
        self, session: str, person: str, *args: Any, **kw: Any
    ) -> Any:
        return await self._on(person, "run", session, person, *args, **kw)

    async def cancel(self, session: str, person: str) -> Any:
        return await self._on(person, "cancel", session, person)

    async def output(
        self, session: str, person: str, *args: Any, **kw: Any
    ) -> Any:
        return await self._on(person, "output", session, person, *args, **kw)

    async def health(self, person: str) -> Any:
        """The health of the runner of this person."""
        return await self._on(person, "health")

    async def stop_person(self, person: str, reason: str = "signout") -> None:
        """Stop every running container of `person` on their runner."""
        await self._on(person, "stop_person", person, reason)

    async def aclose(self) -> None:
        """Close every runner client in the pool."""
        for client in self._clients.values():
            await client.aclose()

    async def __aenter__(self) -> RunnerPool:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()
