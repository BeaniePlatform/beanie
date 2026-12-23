"""The admin panel says in the log when a `[collections.NAME]` table matches
no collection of the database, and starts all the same."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.admin import AdminConfig
from tests.support.admin import KEY

pytestmark = pytest.mark.feature

LOGGER = "beanie.platform.access"


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOGGER and record.levelno == logging.WARNING
    ]


async def test_the_admin_panel_warns_about_a_table_that_matches_nothing(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await scratch_db["orders"].insert_one({"n": 1})
    config = AdminConfig(key=KEY, collections={"Orders": CollectionRules()})
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        client = await make_client(config)
        answer = await client.get("/")
    assert answer.status_code == 200
    assert (
        f"table [collections.Orders] matches no collection in {scratch_db.name}"
        in _warnings(caplog)
    )
