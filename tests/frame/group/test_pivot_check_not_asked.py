"""What is not asked about: the check of a pivot is one extra aggregate for the
stages that `Frame.pivot` makes and for no others. Seen with a real driver
listener."""

import pytest

from beanie import Document
from tests.support.commands import AggregateLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Sale(Document):
    region: str
    plan: str
    amount: int = 0


@pytest.fixture
async def sales():
    log = AggregateLog()
    async with scratch_database("pvn", listeners=[log]) as database:
        await init_on(database, Sale)
        await Sale(region="north", plan="free", amount=3).insert()
        log.clear()
        yield log


async def test_a_pipeline_without_a_pivot_is_not_asked_about(sales):
    await Sale.find().frame().count("n").to_list()
    assert len(sales.calls) == 1


async def test_the_plan_of_a_pivot_asks_nothing(sales):
    await Sale.find().frame().pivot(index="region", on="plan").explain()
    assert sales.calls == []


async def test_stages_that_only_look_like_a_pivot_are_not_asked_about(sales):
    frame = (
        Sale.find()
        .frame()
        .raw_stage(
            {
                "$group": {
                    "_id": "$region",
                    "pairs": {
                        "$push": {
                            "k": {
                                "$ifNull": [{"$toString": "$plan"}, "(none)"]
                            },
                            "v": "$amount",
                        }
                    },
                }
            }
        )
        .raw_stage(
            {
                "$replaceWith": {
                    "$mergeObjects": [
                        {"$arrayToObject": "$pairs"},
                        {"region": "$_id"},
                    ]
                }
            }
        )
    )
    assert await frame.to_list() == [{"region": "north", "free": 3}]
    assert len(sales.calls) == 1
