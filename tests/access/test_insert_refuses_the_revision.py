"""Feature test (SEC-AUDIT S3-033): an insert that carries the revision key is
refused loudly, as an update that writes it is, not silently overwritten."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import PolicyError
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

REVISED = "s3_revised"


class Plain(Document):
    name: str = ""

    class Settings:
        name = "s3_plain_revision"


class Revised(Document):
    name: str = ""

    class Settings:
        name = REVISED
        use_revision = True


@pytest.fixture
async def service() -> AsyncIterator[tuple[DataService, AsyncDatabase[Any]]]:
    async with scratch_database("s3_insert_revision") as db:
        await init_on(db, Revised, Plain, skip_indexes=True)
        yield (
            DataService(
                db,
                Policy(mode=Mode.FULL),
                audit=MemoryAudit(),
                models={REVISED: Revised, "s3_plain_revision": Plain},
            ),
            db,
        )


FORGED = {"$uuid": "00000000-0000-4000-8000-000000000000"}


@pytest.mark.parametrize("dry_run", [True, False])
async def test_a_plain_model_does_not_drop_the_revision_key_silently(
    service: tuple[DataService, AsyncDatabase[Any]], dry_run: bool
) -> None:
    data, db = service
    with pytest.raises(PolicyError) as refused:
        await data.insert(
            "s3_plain_revision",
            [{"name": "f", "_revision_id": FORGED}],
            dry_run=dry_run,
        )
    assert "insert" in str(refused.value).lower()
    assert refused.value.beanie_hint
    assert await db["s3_plain_revision"].count_documents({}) == 0
    done = await data.insert("s3_plain_revision", [{"name": "f"}])
    assert done.affected == 1


@pytest.mark.parametrize("dry_run", [True, False])
async def test_an_insert_that_carries_the_revision_is_refused(
    service: tuple[DataService, AsyncDatabase[Any]], dry_run: bool
) -> None:
    data, db = service
    with pytest.raises(PolicyError) as refused:
        await data.insert(
            REVISED,
            [
                {
                    "name": "f",
                    "_revision_id": {
                        "$uuid": "00000000-0000-4000-8000-000000000000"
                    },
                }
            ],
            dry_run=dry_run,
        )
    assert "revision" in str(refused.value).lower()
    assert "insert" in str(refused.value).lower()
    hint = refused.value.beanie_hint
    assert hint is not None
    assert "insert" in hint.lower()
    assert "update" not in str(refused.value).lower()
    assert refused.value.beanie_hint
    assert await db[REVISED].count_documents({}) == 0


async def test_an_insert_without_the_revision_is_written(
    service: tuple[DataService, AsyncDatabase[Any]],
) -> None:
    data, db = service
    done = await data.insert(REVISED, [{"name": "f"}])
    assert done.affected == 1
    row = await db[REVISED].find_one({})
    assert row is not None
    assert row["_revision_id"] is not None
