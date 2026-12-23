"""
The one bounded fetch of a JSON object from a provider (the key set of an
external provider, the discovery document and the token endpoint of an OIDC
provider).

Rules followed: a total time for the whole answer however slowly it comes, a
size limit read in pieces (a body is never held whole before the limit), no
redirect followed (a redirect is an answer that is not 200), the text read as
UTF-8 JSON with one refusal for every unreadable text (`loads_utf8`), and a
top level that is an object. Every failure is one `_ProviderFetchError`, which
each caller turns into the error of its own kind, with its own subject
("the JWKS", "the discovery document").
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from beanie._optional import missing
from beanie.auth._json_text import loads_utf8
from beanie.exceptions._auth import _ProviderFetchError

try:
    import httpx2
except ModuleNotFoundError as error:
    raise missing(error, extra="auth-jwt") from error

# bytes read of an answer that is not 200, for the error code it may carry
ERROR_BODY_BYTES: Final = 2048


@dataclass(frozen=True, slots=True)
class FetchedBytes:
    """The raw bytes a provider answered, and the headers it came with."""

    body: bytes
    headers: httpx2.Headers
    found: bool = True


@dataclass(frozen=True, slots=True)
class FetchedObject:
    """The JSON object a provider answered, and the headers it came with."""

    body: dict[str, Any]
    headers: httpx2.Headers


def provider_client(
    transport: httpx2.AsyncBaseTransport | None, timeout: float
) -> httpx2.AsyncClient:
    """
    The one kind of client every request to a provider uses, so that the
    proxy of the environment and its exceptions apply to all of them. It
    never follows a redirect.
    """
    return httpx2.AsyncClient(
        transport=transport, timeout=timeout, follow_redirects=False
    )


async def _start_of_body(response: httpx2.Response) -> bytes:
    chunks: list[bytes] = []
    size = 0
    try:
        async for chunk in response.aiter_bytes():
            chunks.append(chunk)
            size += len(chunk)
            if size >= ERROR_BODY_BYTES:
                break
    except httpx2.HTTPError:
        pass  # the status is the answer, the body only adds a code
    return b"".join(chunks)[:ERROR_BODY_BYTES]


async def fetch_bytes(
    url: str,
    *,
    method: str = "GET",
    data: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    transport: httpx2.AsyncBaseTransport | None,
    total_timeout: float,
    request_timeout: float,
    max_bytes: int,
    allow_not_found: bool = False,
) -> FetchedBytes:
    """
    One request whose answer must be a 200 with at most `max_bytes` bytes, all
    of it within `total_timeout` seconds (`request_timeout` is the limit of
    each step of the client). When `allow_not_found` is True, HTTP 404 returns
    `FetchedBytes(body=b"", headers=..., found=False)`. Raises
    `_ProviderFetchError` on any other failure.
    """
    try:
        async with (
            asyncio.timeout(total_timeout),
            provider_client(transport, request_timeout) as http,
            http.stream(method, url, data=data, headers=headers) as response,
        ):
            if response.status_code == 404 and allow_not_found:
                return FetchedBytes(
                    body=b"", headers=response.headers, found=False
                )
            if response.status_code != 200:
                raise _ProviderFetchError(
                    f"answered with HTTP {response.status_code}",
                    hint="Check the address and the availability of the "
                    "provider.",
                    error_body=await _start_of_body(response),
                )
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise _ProviderFetchError(
                        "is too big",
                        hint=f"The answer may have at most {max_bytes} "
                        "bytes: check that the address is the one of the "
                        "provider.",
                    )
                chunks.append(chunk)
            answered = response.headers
    except (httpx2.HTTPError, httpx2.InvalidURL) as error:
        raise _ProviderFetchError(
            f"could not be fetched: {error}",
            hint="Check the address, the network and the proxy settings.",
        ) from error
    except TimeoutError as error:
        raise _ProviderFetchError(
            "took too long",
            hint="Check the provider's availability and response time.",
        ) from error
    return FetchedBytes(body=b"".join(chunks), headers=answered, found=True)


async def fetch_object(
    url: str,
    *,
    method: str = "GET",
    data: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    transport: httpx2.AsyncBaseTransport | None,
    total_timeout: float,
    request_timeout: float,
    max_bytes: int,
) -> FetchedObject:
    """
    One request whose answer must be a 200 with a JSON object of at most
    `max_bytes`, all of it within `total_timeout` seconds (`request_timeout`
    is the limit of each step of the client). Raises `_ProviderFetchError`.
    """
    fetched = await fetch_bytes(
        url,
        method=method,
        data=data,
        headers=headers,
        transport=transport,
        total_timeout=total_timeout,
        request_timeout=request_timeout,
        max_bytes=max_bytes,
    )
    try:
        body = loads_utf8(fetched.body)
    except ValueError as error:
        raise _ProviderFetchError(
            "is not JSON",
            hint="The address must answer with a JSON object.",
        ) from error
    if not isinstance(body, dict):
        raise _ProviderFetchError(
            "is not an object",
            hint="The address must answer with a JSON object.",
        )
    return FetchedObject(body=body, headers=fetched.headers)
