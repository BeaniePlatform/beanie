"""Feature tests: the assistant panel names only the collections the role may open."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, Principal
from tests.support.admin import SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Ledger(Document):
    entry: str

    class Settings:
        name = "as_ledger"


class Memo(Document):
    note: str

    class Settings:
        name = "as_memo"


@pytest.fixture
async def client(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> SessionClient:
    await init_on(scratch_db, Ledger, Memo)
    await scratch_db["as_ledger"].insert_one({"entry": "e"})
    await scratch_db["as_memo"].insert_one({"note": "n"})
    return await make_embedded_client(
        models=[Ledger, Memo],
        config_options={"assistant": True},
        person=Principal(
            name="ann",
            user_id="ann",
            roles=(
                AccessRole(
                    name="memo-only",
                    mode=Mode.READ_ONLY,
                    collections=Collections.ALL,
                    exclude=(Name("as_ledger"),),
                    rights=frozenset(
                        {Right.READ, Right.QUERY, Right.ASSISTANT}
                    ),
                ),
            ),
        ),
    )


async def test_the_context_line_names_a_collection_the_role_may_open(
    client: SessionClient,
) -> None:
    page = await client.get(
        "/assistant/context", params={"page_url": "/c/as_memo"}
    )
    assert page.status_code == 200
    assert "Looking at" in page.text
    assert "as_memo" in page.text


async def test_the_context_line_names_nothing_of_a_closed_collection(
    client: SessionClient,
) -> None:
    page = await client.get(
        "/assistant/context", params={"page_url": "/c/as_ledger"}
    )
    assert page.status_code == 200
    assert "Looking at" not in page.text
    assert "as_ledger" not in page.text
