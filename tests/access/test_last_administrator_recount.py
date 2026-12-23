"""Two administrators removed at the same moment, the second while the first
removal is held up in the database: the first one sees that nobody would be
left, is refused and gets its roles back.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pymongo import AsyncMongoClient, monitoring

from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError
from beanie.platform.access._accounts import LAST_ADMINISTRATOR, Accounts
from tests.support.database import server_dsn, unique_database_name
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature


class _Modify(monitoring.CommandListener):
    """Says when the first findAndModify (the drop of the roles) reached the server."""

    def __init__(self) -> None:
        self.sent = asyncio.Event()

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "findAndModify":
            self.sent.set()

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


async def test_the_removal_held_up_in_the_database_is_refused_by_the_recount() -> (
    None
):
    modify = _Modify()
    name = unique_database_name("acc_recount")
    ann_client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name(), event_listeners=[modify]
    ) as ann_client:
        try:
            accounts = Accounts(ann_client[name])
            await accounts._start()
            await accounts.create_user(
                "ann", [ADMINISTRATOR.name], password="a long password 1"
            )
            await accounts.create_user(
                "bob", [ADMINISTRATOR.name], password="a long password 2"
            )
            modify.sent.clear()
            async with failpoint(
                ann_client,
                mode={"times": 1},
                data={
                    "failCommands": ["findAndModify"],
                    "blockConnection": True,
                    "blockTimeMS": 1500,
                },
            ):
                first = asyncio.create_task(
                    accounts.delete_user_keeping_an_administrator("ann")
                )
                await modify.sent.wait()
                # ann still holds the role in the database: bob may go
                await accounts.delete_user_keeping_an_administrator("bob")
                with pytest.raises(AccessError) as refused:
                    await first
            assert refused.value.args[0] == LAST_ADMINISTRATOR
            assert refused.value.beanie_hint == (
                "Make another user an administrator first."
            )
            assert (await accounts.get_user("ann")).roles == ("admin",)
            assert [u.name for u in await accounts.users()] == ["ann"]
        finally:
            await ann_client.drop_database(name)
