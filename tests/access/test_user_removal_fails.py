"""A removal of a person that the database refuses leaves the person as they
were: the same roles, the same name, the tokens that still work. Nothing is
lowered, nothing is half removed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from tests.support.database import (
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import ALWAYS_ON, failpoint, unique_app_name

pytestmark = pytest.mark.feature

VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)


@pytest.fixture
async def client() -> AsyncIterator[AsyncMongoClient[Any]]:
    found: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as found:
        yield found


@pytest.fixture
async def accounts(
    client: AsyncMongoClient[Any],
) -> AsyncIterator[Accounts]:
    name = unique_database_name("acc_removal")
    try:
        found = Accounts(client[name])
        await found._start()
        await found.create_role(VIEWER)
        await found.create_user(
            "ann", [ADMINISTRATOR.name], password="a long password 1"
        )
        await found.create_user(
            "bob", [ADMINISTRATOR.name], password="a long password 2"
        )
        yield found
    finally:
        await client.drop_database(name)


@pytest.mark.parametrize(
    "mode",
    [ALWAYS_ON, {"skip": 1}, {"skip": 2}],
    ids=["first", "second", "third"],
)
async def test_a_removal_the_database_refuses_leaves_the_administrator_whole(
    accounts: Accounts,
    client: AsyncMongoClient[Any],
    mode: object,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The first, the second or the third delete of the removal fails (the
    tokens, the identifiers, the person): in each case the person is whole."""
    secret, _ = await accounts.create_token("ann", "laptop")
    async with failpoint(
        client, mode=mode, data={"failCommands": ["delete"], "errorCode": 2}
    ):
        with pytest.raises(OperationFailure) as refused:
            await accounts.delete_user_keeping_an_administrator("ann")
    # the error of the database itself, not one of the putting back
    assert refused.value.code == 2
    # nothing had to be put back twice or in vain
    assert caplog.records == []
    assert await accounts.auth.identifier_model.find().count() == 2
    assert (await accounts.get_user("ann")).roles == ("admin",)
    assert [t.name for t in await accounts.tokens("ann")] == ["laptop"]
    found = await accounts.find_token(secret)
    assert found is not None
    assert found.name == "ann"
    assert await accounts.sign_in("ann", "a long password 1") is not None


@pytest.mark.parametrize(
    "commands, what",
    [
        (["delete", "insert"], "the AdminToken of a person"),
        (["delete", "findAndModify"], "the roles of 'ann'"),
    ],
    ids=["tokens", "roles"],
)
async def test_what_cannot_be_put_back_is_logged_and_the_removal_error_stays(
    accounts: Accounts,
    client: AsyncMongoClient[Any],
    caplog: pytest.LogCaptureFixture,
    commands: list[str],
    what: str,
) -> None:
    await accounts.create_token("ann", "laptop")
    async with failpoint(
        client,
        mode={"skip": 1},
        data={"failCommands": commands, "errorCode": 2},
    ):
        with pytest.raises(OperationFailure) as refused:
            await accounts.delete_user_keeping_an_administrator("ann")
    assert refused.value.code == 2
    [record] = caplog.records
    assert record.levelname == "WARNING"
    assert record.getMessage() == (
        f"{what} could not be put back after a failed removal"
    )
    assert record.exc_info  # the traceback is in the log
