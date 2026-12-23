"""The note that a token mode was lowered goes to the beanie.platform.mcp logger as a warning, not to stderr."""

import logging
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import Session, server_router
from tests.support.database import scratch_database
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_note") as db:
        yield db


async def _first_request(db: AsyncDatabase[Any]) -> None:
    config = McpConfig(mode=Mode.READ_ONLY, run=RunMode.SERVER)
    session = Session(
        db, Privileges(), cast(Any, MemoryAudit()), QueryStore(), config, ()
    )
    await session.accounts._start(indexes=True)
    await session.accounts.create_user("cy", [ADMINISTRATOR.name])
    token, _ = await session.accounts.create_token("cy", "t", mode=Mode.FULL)
    router = server_router(session, config, LOCALHOST)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(
            app=router, raise_app_exceptions=False, client=("10.0.0.1", 1)
        ),
        base_url="http://test",
    ) as client:
        await client.post("/mcp", headers={"Authorization": f"Bearer {token}"})


async def test_lowered_mode_note_is_logged_not_printed(
    shop: AsyncDatabase[Any],
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    with caplog.at_level(logging.DEBUG, logger="beanie.platform.mcp"):
        await _first_request(shop)
    assert (
        "lowered to read-only by the server mode" not in capfd.readouterr().err
    )
    notes = [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == "beanie.platform.mcp"
    ]
    assert notes == [
        (
            logging.WARNING,
            'user "cy", token "t": the mode of your token is full, lowered '
            "to read-only by the server mode",
        )
    ]
