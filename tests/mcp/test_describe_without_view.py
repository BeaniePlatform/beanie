"""Feature test (SEC-AUDIT S3-002): a right without View on one collection
does not break `describe`, the entry point of a client."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

SHELF = "s3_shelf"
VAULT = "s3_vault"
HIDDEN = "s3_hidden"


class Shelf(Document):
    label: str = ""

    class Settings:
        name = SHELF


class Vault(Document):
    note: str = ""

    class Settings:
        name = VAULT


class Hidden(Document):
    secret: str = ""

    class Settings:
        name = HIDDEN


@pytest.fixture
async def database() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("s3_describe_view") as db:
        await init_on(db, Shelf, Vault, Hidden)
        await Shelf(label="a").insert()
        await Vault(note="b").insert()
        await Hidden(secret="topsecret").insert()
        yield db


@pytest.mark.parametrize(
    "other_rights",
    [{Right.HISTORY}, {Right.EXPORT}, {Right.QUERY}],
)
async def test_describe_lists_what_can_be_viewed_when_another_right_has_no_view(
    database: AsyncDatabase[Any], other_rights: set[Right]
) -> None:
    reader = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name(SHELF),),
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    partial = AccessRole(
        name="partial",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name(VAULT),),
        rights=frozenset(other_rights),
    )
    service = DataService(
        database,
        Policy(mode=Mode.FULL, person=effective([reader, partial])),
        models={SHELF: Shelf, VAULT: Vault, HIDDEN: Hidden},
    )
    answer = await Toolbox(service).call("describe", {})
    assert answer["ok"] is True, answer
    listed = {c["name"]: c for c in answer["collections"]}
    # Admin lists its collections with `service.collection_names()` too: the
    # two doors list the same set for the same role (one rule, Rule 2b)
    assert sorted(listed) == await service.collection_names()
    assert set(listed) == {SHELF, VAULT}
    # a collection with View and Query still has its count
    assert listed[SHELF]["documents"] == 1
    # a collection with only another right is listed with no count
    assert listed[VAULT]["documents"] is None
    # nothing of a collection the role has no right on
    assert HIDDEN not in str(answer)
    assert "topsecret" not in str(answer)
