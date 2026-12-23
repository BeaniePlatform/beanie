"""Unit tests for how MCP tool calls format `ExternalError` subclasses."""

import asyncio
from typing import Any

import pytest

from beanie._modes import Mode
from beanie.exceptions import (
    BeanieError,
    DatabaseRefusedError,
    ExternalError,
    QueryStoreUnavailableError,
)
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Tool, Toolbox
from tests.support.database import scratch_database

pytestmark = pytest.mark.unit


class _FaultyToolbox(Toolbox):
    """Toolbox adding two tools that raise specific `ExternalError` instances."""

    def tools(self) -> list[Tool]:
        def _make(name: str, error: BeanieError) -> Tool:
            async def _handler(_arguments: dict[str, Any]) -> dict[str, Any]:
                await asyncio.sleep(0)
                raise error

            return Tool(name, "faulty tool", {"type": "object"}, _handler)

        return [
            *super().tools(),
            _make(
                "failed",
                DatabaseRefusedError(
                    "the database refused the request (X)",
                    hint="look in the log",
                    code="database_failed",
                ),
            ),
            _make("other", ExternalError("host db-3.internal refused")),
            _make(
                "store",
                QueryStoreUnavailableError(
                    "'weekly' could not be saved (ServerSelectionTimeoutError)",
                    hint="The database may be unreachable, or the database "
                    "user may not write the service collection.",
                ),
            ),
        ]


async def test_database_refused_error_message_and_hint_are_shown() -> None:
    async with scratch_database("mcp_err") as db:
        box = _FaultyToolbox(
            DataService(db, Policy(mode=Mode.FULL), models={})
        )
        answer = await box.call("failed", {})
    assert answer["ok"] is False
    assert answer["error"] == "the database refused the request (X)"
    assert answer["hint"] == "look in the log"


async def test_generic_external_error_text_is_hidden_as_internal_error() -> (
    None
):
    async with scratch_database("mcp_err") as db:
        box = _FaultyToolbox(
            DataService(db, Policy(mode=Mode.FULL), models={})
        )
        answer = await box.call("other", {})
    assert answer["ok"] is False
    assert "db-3.internal" not in answer["error"]
    assert answer["error"].startswith(
        "the request could not be processed because of an internal error"
    )
    assert "ExternalError" in answer["error"]


async def test_an_unavailable_query_store_is_said_with_its_own_hint() -> None:
    async with scratch_database("mcp_err") as db:
        box = _FaultyToolbox(
            DataService(db, Policy(mode=Mode.FULL), models={})
        )
        answer = await box.call("store", {})
    assert answer == {
        "ok": False,
        "error": "'weekly' could not be saved (ServerSelectionTimeoutError)",
        "hint": "The database may be unreachable, or the database user may "
        "not write the service collection.",
    }
