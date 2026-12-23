"""A `[collections.NAME]` table that names no collection of the database is
a typo more often than not: both servers say so in the log when they start,
and start all the same."""

from __future__ import annotations

import logging

import pytest

from beanie import Document
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import open_toolbox
from tests.support.database import init_on, scratch_database, server_dsn

pytestmark = pytest.mark.feature

LOGGER = "beanie.platform.access"


class Order(Document):
    n: int = 0

    class Settings:
        name = "orders"


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOGGER and record.levelno == logging.WARNING
    ]


async def test_the_mcp_server_warns_about_a_table_that_matches_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = McpConfig(
        collections={
            "orders": CollectionRules(),
            "Orders": CollectionRules(),
        }
    )
    async with scratch_database("unmatched") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_one({"n": 1})
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            async with open_toolbox(
                server_dsn(), db.name, config, models=[Order]
            ):
                pass
        name = db.name
    assert _warnings(caplog) == [
        f"table [collections.Orders] matches no collection in {name}"
    ]
