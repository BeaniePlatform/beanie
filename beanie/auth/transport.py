"""
The transport that the login code of Beanie sends its requests through, as a
protocol. A test passes a fake one (for example an `httpx2.MockTransport`);
production code passes none. The signature does not name the HTTP library
inside, so that library can change without a change of the public API.
"""

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class AsyncTransport(Protocol):
    """Something that answers one HTTP request: the method of the transport
    classes of httpx2 (`handle_async_request`) and a way to close it."""

    async def handle_async_request(self, request: Any) -> Any: ...

    async def aclose(self) -> None: ...


__all__ = [
    "AsyncTransport",
]
