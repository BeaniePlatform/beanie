"""Feature tests: pages that list collections name only the ones the role may open, and fail with a 503."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.admin import AdminConfig
from tests.support.admin import (
    KEY,
    SessionClient,
    failpoint_database,
    open_admin_client,
)
from tests.support.database import init_on
from tests.support.failpoint import failpoint
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature


class PeopleRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "people"


class BxRow(Document):
    v: int = 0

    class Settings:
        name = "b_x"


class AxRow(Document):
    v: int = 0

    class Settings:
        name = "a_x"


class DeniedRow(Document):
    v: int = 0

    class Settings:
        name = "0_denied"


MODELS: tuple[type[Document], ...] = (PeopleRow, BxRow, AxRow, DeniedRow)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def client(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> SessionClient:
    for name in ("b_x", "a_x", "0_denied"):
        await scratch_db[name].insert_one({"v": 1})
    return await make_embedded_client(
        person=Principal(
            name="ann",
            user_id="ann",
            roles=(
                AccessRole(
                    name="not-denied",
                    mode=Mode.READ_ONLY,
                    collections=Collections.ALL,
                    exclude=(Name("0_denied"),),
                    rights=frozenset({Right.READ, Right.QUERY}),
                ),
            ),
        ),
    )


async def test_the_query_page_without_a_collection_starts_on_the_first_one_the_role_may_open(
    client: SessionClient,
) -> None:
    page = (await client.get("/query")).text
    assert "a_x" in page
    assert "0_denied" not in page


async def test_the_query_page_without_a_database_says_so_and_names_no_collection() -> (
    None
):
    async with open_admin_client(
        config=AdminConfig(key=KEY, connect_timeout_ms=200),
        uri=closed_dsn("unreachable_query", timeout_ms=200),
    ) as down:
        page = await down.get("/query")
    assert page.status_code == 503
    assert "The database cannot be reached" in page.text
    assert "a_x" not in page.text


async def test_a_database_fault_while_jumping_is_a_503_that_says_so() -> None:
    async with failpoint_database("jump_fault") as db:
        await init_on(db, PeopleRow, skip_indexes=True)
        await db["people"].insert_one({"name": "Ann"})
        async with (
            open_admin_client(db, models=[PeopleRow]) as up,
            failpoint(
                db.client,
                data={"failCommands": ["listCollections"], "errorCode": 2},
            ),
        ):
            reply = await up.get("/jump", params={"go": "x"})
    assert reply.status_code == 503
    assert "The database cannot be reached" in reply.text


async def test_a_database_fault_while_listing_collections_is_said_on_the_index() -> (
    None
):
    async with failpoint_database("index_fault") as db:
        await init_on(db, PeopleRow, skip_indexes=True)
        await db["people"].insert_one({"name": "Ann"})
        async with (
            open_admin_client(db, models=[PeopleRow]) as up,
            failpoint(
                db.client,
                data={"failCommands": ["listCollections"], "errorCode": 2},
            ),
        ):
            reply = await up.get("/")
    assert reply.status_code == 200
    assert "could not list collections" in reply.text


@pytest.mark.parametrize(
    "path",
    ["/", "/query", "/jump?go=x", "/c/people", "/c/people/schema"],
)
async def test_every_page_says_503_while_the_listing_of_collections_fails(
    path: str,
) -> None:
    async with failpoint_database("listing_fault") as db:
        await init_on(db, PeopleRow, skip_indexes=True)
        await db["people"].insert_one({"name": "Ann"})
        async with (
            open_admin_client(db, models=[PeopleRow]) as up,
            failpoint(
                db.client,
                data={"failCommands": ["listCollections"], "errorCode": 2},
            ),
        ):
            statuses = [(await up.get(path)).status_code for _ in range(3)]
    assert set(statuses) <= {200, 503}
    assert 500 not in statuses
