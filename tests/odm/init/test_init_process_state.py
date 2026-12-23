"""docs/odm/testing.md and docs/odm/init.md: `init_beanie` keeps some state
for the whole process (which databases a class was used with, the one look for
rows of the plain class name of a family); `beanie.testing.reset()` forgets
all of it, so the next `init_beanie` starts like a fresh process."""

import warnings

import pytest

from beanie import Document, init_beanie
from beanie.database import Database
from beanie.exceptions import (
    CollectionNotInitializedError,
    DatabaseMismatchError,
)
from beanie.testing import reset
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Ledger(Document):
    entries: int = 0


class Shape(Document):
    name: str = ""

    class Settings:
        name = "shapes"
        is_root = True


class Circle(Shape):
    radius: float = 0


@pytest.fixture
async def database():
    async with scratch_database("state") as database:
        yield database


@pytest.fixture
async def other():
    async with scratch_database("state_other") as other:
        yield other


async def test_reset_forgets_the_databases_a_class_was_used_with(
    database, other
):
    await init_beanie(
        database=database, document_models=[Ledger], databases=[other]
    )
    async with Database(other):
        assert await Ledger.find_all().to_list() == []

    reset()

    again = await init_beanie(database=database, document_models=[Ledger])
    async with Database(other):
        with pytest.raises(DatabaseMismatchError):
            await Ledger.find_all().to_list()
    await again.close()


async def test_a_class_is_not_set_up_after_reset(database):
    await init_beanie(database=database, document_models=[Ledger])

    reset()

    with pytest.raises(CollectionNotInitializedError):
        Ledger.get_pymongo_collection()


async def test_the_look_for_rows_of_the_plain_class_name_runs_again_after_reset(
    database,
):
    # a row that Beanie 2 wrote for a member of a union holds the plain name
    await database["shapes"].insert_one({"_class_id": "Circle"})

    async def init_and_count_warnings() -> int:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = await init_beanie(
                database=database, document_models=[Shape, Circle]
            )
        await result.close()
        return sum("plain" in str(warning.message) for warning in caught)

    assert await init_and_count_warnings() == 1
    reset()
    assert await init_and_count_warnings() == 1
