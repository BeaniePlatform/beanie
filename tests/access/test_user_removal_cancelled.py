"""A removal of a person that is cancelled while the database works on it
(the request of the client is dropped, a timeout of the host) ends as a whole:
the person is deleted with everything of theirs, or is as they were. Never a
administrator with no roles and no tokens.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo import AsyncMongoClient, monitoring

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import UserNotFoundError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from tests.support.database import server_dsn, unique_database_name
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.search import eventually

pytestmark = pytest.mark.feature

PASSWORD = "a long password 1"
VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)


class _Delete(monitoring.CommandListener):
    """Says when the first delete reached the server."""

    def __init__(self) -> None:
        self.sent = asyncio.Event()

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "delete":
            self.sent.set()

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


@pytest.fixture
def delete() -> _Delete:
    return _Delete()


@pytest.fixture
async def client(delete: _Delete) -> AsyncIterator[AsyncMongoClient[Any]]:
    found: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name(), event_listeners=[delete]
    ) as found:
        yield found


@pytest.fixture
async def accounts(
    client: AsyncMongoClient[Any],
) -> AsyncIterator[Accounts]:
    name = unique_database_name("acc_cancel")
    try:
        found = Accounts(client[name])
        await found._start()
        await found.create_role(VIEWER)
        await found.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
        await found.create_user(
            "bob", [ADMINISTRATOR.name], password="a long password 2"
        )
        await found.create_token("ann", "laptop")
        yield found
    finally:
        await client.drop_database(name)


async def _state(accounts: Accounts) -> str:
    """`whole`, `gone` or the half that must never be seen."""
    try:
        roles = (await accounts.get_user("ann")).roles
    except UserNotFoundError:
        roles = None
    tokens = [t.name for t in await accounts.tokens("ann")]
    signs_in = await accounts.sign_in("ann", PASSWORD) is not None
    if roles == ("admin",) and tokens == ["laptop"] and signs_in:
        return "whole"
    if roles is None and tokens == [] and not signs_in:
        return "gone"
    return f"half: roles {roles}, tokens {tokens}, signs in {signs_in}"


@pytest.mark.parametrize("keeping", [True, False], ids=["keeping", "plain"])
async def test_a_cancelled_removal_ends_whole_or_gone(
    accounts: Accounts,
    client: AsyncMongoClient[Any],
    delete: _Delete,
    keeping: bool,
) -> None:
    async with failpoint(
        client,
        mode={"times": 1},
        data={
            "failCommands": ["delete"],
            "blockConnection": True,
            "blockTimeMS": 1500,
        },
    ):
        removal = asyncio.create_task(
            accounts.delete_user_keeping_an_administrator("ann")
            if keeping
            else accounts.delete_user("ann")
        )
        await delete.sent.wait()
        removal.cancel()
        with pytest.raises(asyncio.CancelledError):
            await removal
        # the delete that was sent still runs on the server: wait for its end
        await eventually(
            lambda: _state(accounts),
            lambda state: state in ("whole", "gone"),
            "the person is neither whole nor gone",
            timeout=10,
        )


# A program of its own: the Beanie models are bound to one client, so the
# removal that is cut short by the end of its loop must not share them with
# the loop of the test.
_CUT_SHORT_BY_THE_END_OF_THE_LOOP = """
import asyncio
import sys

from pymongo import AsyncMongoClient, monitoring

from beanie.platform.access._accounts import Accounts


class Delete(monitoring.CommandListener):
    def __init__(self):
        self.sent = asyncio.Event()

    def started(self, event):
        if event.command_name == "delete":
            self.sent.set()

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


async def main():
    dsn, app_name, database = sys.argv[1:]
    delete = Delete()
    client = AsyncMongoClient(dsn, appName=app_name, event_listeners=[delete])
    accounts = Accounts(client[database])
    await accounts._start()
    removal = asyncio.ensure_future(accounts.delete_user_keeping_an_administrator("ann"))
    await delete.sent.wait()
    removal.cancel()


asyncio.run(main())
"""


async def test_a_removal_cut_short_by_the_end_of_the_loop_ends_whole_or_gone(
    accounts: Accounts, client: AsyncMongoClient[Any]
) -> None:
    app_name = client.options.pool_options.metadata["application"]["name"]
    async with failpoint(
        client,
        mode={"times": 1},
        data={
            "failCommands": ["delete"],
            "blockConnection": True,
            "blockTimeMS": 1500,
        },
    ):
        program = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _CUT_SHORT_BY_THE_END_OF_THE_LOOP,
            server_dsn(),
            app_name,
            accounts.database.name,
        )
        assert await program.wait() == 0
        await eventually(
            lambda: _state(accounts),
            lambda state: state in ("whole", "gone"),
            "the person is neither whole nor gone",
            timeout=10,
        )
    if await _state(accounts) == "gone":
        # the name is free again: nothing of the person is left behind
        await accounts.create_user(
            "ann", [ADMINISTRATOR.name], password=PASSWORD
        )


async def test_a_person_left_without_identifiers_is_removed_by_name(
    accounts: Accounts,
) -> None:
    # what a removal cut short after its second delete leaves behind: the
    # tokens and the identifiers are gone, the person is not
    doc = await accounts.auth.find_user("username", "bob")
    await accounts._models.token.find({"user_id": doc.id}).delete()
    await accounts._models.identifier.find({"user_id": doc.id}).delete()
    with pytest.raises(UserNotFoundError):
        await accounts.get_user("bob")
    await accounts.delete_user("bob")
    assert await accounts._models.user.find_one({"_id": doc.id}) is None
    await accounts.create_user("bob", [ADMINISTRATOR.name], password=PASSWORD)


async def test_a_name_nobody_holds_is_still_not_found(
    accounts: Accounts,
) -> None:
    with pytest.raises(UserNotFoundError):
        await accounts.delete_user("nobody")
