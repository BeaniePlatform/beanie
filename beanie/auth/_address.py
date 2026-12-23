"""
The address of a client, for the login limits.

There is one way to get it: the address the application server put in the
connection. Behind a reverse proxy that address is the proxy, unless the
server is told to trust it: run uvicorn with `--proxy-headers` and
`--forwarded-allow-ips` set to the address of the proxy, and it rewrites the
client of every request from `X-Forwarded-For`, but only for requests that
come from a trusted proxy. Beanie never reads a forwarded header itself, so a
stranger cannot choose the address that is counted.
"""

from __future__ import annotations

import logging
from typing import Any

from beanie._net import limit_key

__all__ = [
    "LOGGER",
    "SharedAddressWatch",
    "client_address",
    "limit_key",
    "warn_address_locked",
]

LOGGER = logging.getLogger("beanie.auth")


def client_address(connection: Any) -> str | None:
    """The host of the client of a Starlette or FastAPI request or
    connection, None when the server gives none."""
    client = connection.client
    return client.host if client else None


class SharedAddressWatch:
    """
    Says once that every client seen so far has the same address: a reverse
    proxy that does not pass the client address on. `seen` is called for each
    successful login with the address and a name of the client.
    """

    def __init__(self, *, clients: int = 5) -> None:
        self._clients = clients
        self._names: set[str] = set()
        self._addresses: set[str] = set()
        self._done = False

    def seen(self, address: str | None, client: str) -> None:
        if self._done or not address:
            return
        if len(self._names) < self._clients:
            self._names.add(client)
        if len(self._addresses) < 2:
            self._addresses.add(address)
        if len(self._names) >= self._clients and len(self._addresses) == 1:
            self._done = True
            LOGGER.warning(
                "all %s users that logged in so far came from the same "
                "address (%s). Behind a reverse proxy every client has that "
                "address and shares its login limit. Pass the client address "
                "on: run the application server with --proxy-headers and "
                "--forwarded-allow-ips set to the address of the proxy.",
                len(self._names),
                address,
            )


def warn_address_locked(address: str) -> None:
    """Say that an address hit its limit, and what to do when that address
    is a reverse proxy shared by every client."""
    LOGGER.warning(
        "the login limit for the address %s is reached. If %s is a reverse "
        "proxy, every client shares it and is locked together. Pass the "
        "client address on: run the application server with --proxy-headers "
        "and --forwarded-allow-ips set to the address of the proxy.",
        address,
        address,
    )
