"""No client pipeline may use $collStats or $indexStats."""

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
from beanie.platform.access._validate import validate_pipeline
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Order(Document):
    n: int = 0

    class Settings:
        name = "orders"


STAGES = ["$collStats", "$indexStats"]
FULL = Policy(mode=Mode.FULL)


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("access_server_stats") as db:
        await init_on(db, Order)
        await db["orders"].insert_many([{"n": i} for i in range(3)])
        yield db


@pytest.mark.parametrize("stage", STAGES)
def test_the_gate_refuses_the_stage_for_every_policy(stage: str) -> None:
    with pytest.raises(PolicyError, match="administrative and never allowed"):
        validate_pipeline([{stage: {}}], FULL)


@pytest.mark.parametrize("stage", STAGES)
def test_the_gate_refuses_the_stage_inside_a_join(stage: str) -> None:
    with pytest.raises(PolicyError, match="administrative and never allowed"):
        validate_pipeline(
            [{"$unionWith": {"coll": "orders", "pipeline": [{stage: {}}]}}],
            FULL,
        )


@pytest.mark.parametrize("stage", STAGES)
async def test_the_data_service_refuses_the_stage(
    shop: AsyncDatabase[Any], stage: str
) -> None:
    service = DataService(
        shop, FULL, audit=MemoryAudit(), models={"orders": Order}
    )
    with pytest.raises(PolicyError) as error:
        await service.aggregate("orders", [{stage: {}}])
    assert error.value.beanie_hint


async def test_the_index_usage_of_a_collection_is_still_readable_inside() -> (
    None
):
    async with scratch_database("access_index_usage") as db:
        await init_on(db, Order)
        await db["orders"].create_index("n", name="by_n")
        await db["orders"].insert_one({"n": 1})
        service = DataService(
            db, Policy(mode=Mode.READ_ONLY), models={"orders": Order}
        )
        usage = await service.index_usage("orders")
        assert set(usage) >= {"_id_", "by_n"}
        assert all(isinstance(ops, int) for ops, _since in usage.values())
