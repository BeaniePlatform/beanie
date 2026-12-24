"""Revoking the last way in of the last administrator refuses before deleting the token."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import LAST_WAY_IN, Accounts
from tests.support.database import require_replica_set, scratch_database

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]

VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_revoke_precheck") as db:
        await require_replica_set(db.client)
        found = Accounts(db)
        await found._start()
        await found.create_role(VIEWER)
        yield found


async def test_revoking_last_way_in_of_last_administrator_never_deletes_token_row(
    accounts: Accounts,
) -> None:
    """Refusing the last token of the last administrator must not delete and re-insert the row."""
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_token("bot", "ci")
    await accounts.create_user("eve", [VIEWER.name])
    await accounts.create_token("eve", "fence")

    collection = accounts._models.token.get_pymongo_collection()
    ci_row = await collection.find_one({"name": "ci"})
    fence_row = await collection.find_one({"name": "fence"})
    assert ci_row is not None
    assert fence_row is not None
    ci_id: Any = ci_row["_id"]
    fence_id: Any = fence_row["_id"]

    deleted_ids: list[Any] = []
    ready = asyncio.Event()

    async def watch_deletes() -> None:
        async with await collection.watch(
            [{"$match": {"operationType": "delete"}}]
        ) as stream:
            ready.set()
            async for event in stream:
                doc_id = event["documentKey"]["_id"]
                deleted_ids.append(doc_id)
                if doc_id == fence_id:
                    return

    watcher = asyncio.create_task(watch_deletes())
    await ready.wait()
    try:
        with pytest.raises(AccessError, match=LAST_WAY_IN) as refused:
            await accounts.revoke_token("bot", "ci")
        assert refused.value.beanie_hint
        assert [t.name for t in await accounts.tokens("bot")] == ["ci"]
        # Trigger a known delete as an oplog fence so all prior events are flushed
        await accounts.revoke_token("eve", "fence")
        await asyncio.wait_for(watcher, timeout=10.0)
    finally:
        if not watcher.done():
            watcher.cancel()

    assert ci_id not in deleted_ids, (
        "revoke_token deleted the last administrator's last token before refusing"
    )
    assert fence_id in deleted_ids
