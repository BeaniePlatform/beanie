"""The server of `beanie admin`: a `uvicorn.Server` that says when it listens.

This module imports uvicorn at once, so it is imported only where the extra
of the server is needed; a missing extra is named by `missing`."""

from collections.abc import Callable
from typing import Any

from beanie._optional import missing

try:
    import uvicorn
except ModuleNotFoundError as error:
    raise missing(error) from error


class AnnouncingServer(uvicorn.Server):
    """A `uvicorn.Server` that calls `announce` once it listens, and never
    when its start fails (an address already taken, an application that does
    not start): for what must be said only to a server that is really up."""

    def __init__(self, config: uvicorn.Config, announce: Callable[[], None]):
        super().__init__(config)
        self._announce = announce

    async def startup(self, sockets: Any = None) -> None:
        # uvicorn ends the process (`SystemExit`) when the start fails, so a
        # return from `startup` means that the server listens
        await super().startup(sockets)
        self._announce()
