"""Feature tests for request body size limits and flash notice code allow-listing."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._security import MAX_BODY, csrf_token
from tests.support.admin import KEY
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


async def _chunks(total: int, size: int = 65_536) -> AsyncIterator[bytes]:
    sent = 0
    while sent < total:
        piece = min(size, total - sent)
        yield b"a" * piece
        sent += piece
        await asyncio.sleep(0)


async def _multipart(total: int, each: int = 500_000) -> AsyncIterator[bytes]:
    sent = 0
    number = 0
    while sent < total:
        head = (
            f'--edge\r\nContent-Disposition: form-data; name="f{number}"'
            "\r\n\r\n"
        ).encode()
        yield head
        async for piece in _chunks(each):
            yield piece
        yield b"\r\n"
        sent += len(head) + each + 2
        number += 1
    yield b"--edge--\r\n"


async def test_oversized_declared_body_is_refused_with_413_and_csp(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    response = await client.post(
        "/notebook/x/cells/c1/code",
        content=b"code=" + b"a" * (MAX_BODY + 1),
        headers={**TOKEN, "content-type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 413
    assert "content-security-policy" in response.headers


async def test_chunked_body_exceeding_limit_is_cut_off_with_413(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    response = await client.post(
        "/notebook/x/cells/c1/code",
        content=_multipart(MAX_BODY + 200_000),
        headers={
            **TOKEN,
            "content-type": "multipart/form-data; boundary=edge",
        },
    )
    assert response.status_code == 413


async def test_oversized_single_field_and_invalid_content_length_are_refused(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    oversized_field = await client.post(
        "/notebook/x/cells/c1/code",
        content=_chunks(MAX_BODY + 200_000),
        headers={**TOKEN, "content-type": "application/x-www-form-urlencoded"},
    )
    assert oversized_field.status_code in (400, 413)

    bad_length = await client.post(
        "/notebook",
        headers={**TOKEN, "content-length": "lots"},
        content=b"",
    )
    assert bad_length.status_code in (400, 413)


@pytest.mark.parametrize("size", [0, 1_000, MAX_BODY])
async def test_body_within_limit_reaches_application(
    make_client: Callable[..., Any], size: int
) -> None:
    client = await make_client()
    response = await client.post(
        "/api/v1/echo-none",
        content=b"a" * size,
        headers=TOKEN,
    )
    assert response.status_code == 404


async def test_notebook_flash_notices_only_accept_known_codes(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(
        AdminConfig(key=KEY, notebook=NotebookMode.LOCAL),
        uri=server_dsn(),
        database_name=scratch_db.name,
    )
    made = await client.post("/notebook", headers=TOKEN)
    notebook = made.headers["location"]
    for path in ("/notebook", notebook):
        spoofed = await client.get(
            f"{path}?flash=Your+session+ended%2C+log+in+again"
        )
        assert "log in again" not in spoofed.text
        known = await client.get(f"{path}?flash=restarted")
        assert "Restarted" in known.text

    for _ in range(60):
        await client.post(f"{notebook}/cells", headers=TOKEN)
    over = await client.post(f"{notebook}/cells", headers=TOKEN)
    assert over.headers["location"].endswith("?flash=cells")
    page = await client.get(over.headers["location"])
    assert "at most 60 cells" in page.text
