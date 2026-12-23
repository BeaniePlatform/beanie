"""The limit of ids that an update or a delete through a link criterion may
select is the setting `max_linked_ids` of the class (default 500 000): more
matching documents raise a `QueryError` that names the real count and the
setting, and nothing is written; exactly the limit works."""

import pytest
from pydantic import ValidationError

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Door(Document):
    height: int


class House(Document):
    name: str
    door: Link[Door]

    class Settings:
        max_linked_ids = 3


class Hut(Document):
    name: str
    door: Link[Door]


async def make_houses(count: int) -> None:
    door = await Door(height=400).insert()
    for number in range(count):
        await House(name=f"house {number}", door=door).insert()


@pytest.fixture
async def database():
    async with init(Door, House, Hut) as database:
        yield database


def tall_houses():
    return House.find(House.door.height > 300, fetch_links=True)


async def names() -> list[str]:
    return sorted(house.name for house in await House.find_all().to_list())


@pytest.mark.usefixtures("database")
def test_the_limit_is_500_000_unless_the_class_sets_it():
    assert Hut.beanie_model.settings.max_linked_ids == 500_000
    assert House.beanie_model.settings.max_linked_ids == 3


async def test_an_update_of_more_documents_than_the_limit_names_the_count(
    database,
):
    await make_houses(6)
    with pytest.raises(QueryError) as caught:
        await tall_houses().update({"$set": {"name": "x"}})
    assert str(caught.value) == (
        "too many documents (6) are selected for the write: more than "
        "max_linked_ids (3) documents do not fit one write. Narrow the "
        "criterion, or raise max_linked_ids, or read the ids yourself and "
        "write them in batches by _id."
    )
    assert caught.value.beanie_hint == (
        "Narrow the criterion, raise max_linked_ids, or write in batches by "
        "_id."
    )
    assert "x" not in await names()


async def test_a_delete_of_more_documents_than_the_limit_removes_nothing(
    database,
):
    await make_houses(4)
    with pytest.raises(QueryError, match=r"too many documents \(4\)"):
        await tall_houses().delete()
    assert len(await names()) == 4


async def test_exactly_the_limit_is_written(database):
    await make_houses(3)
    result = await tall_houses().update({"$set": {"name": "x"}})
    assert result.modified_count == 3
    assert await names() == ["x", "x", "x"]


async def test_a_class_without_the_setting_takes_a_write_above_the_limit_of_3(
    database,
):
    door = await Door(height=400).insert()
    for number in range(5):
        await Hut(name=f"hut {number}", door=door).insert()
    result = await Hut.find(Hut.door.height > 300, fetch_links=True).update(
        {"$set": {"name": "x"}}
    )
    assert result.modified_count == 5


async def test_a_write_with_limit_and_no_link_criterion_has_the_same_limit(
    database,
):
    await make_houses(5)
    with pytest.raises(QueryError, match=r"too many documents \(5\)"):
        await (
            House.find_all()
            .sort("name")
            .limit(5)
            .update({"$set": {"name": "x"}})
        )
    assert "x" not in await names()


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "3"])
async def test_a_limit_that_is_not_a_positive_whole_number_is_refused_at_init(
    bad,
):
    class Bad(Document):
        name: str

        class Settings:
            max_linked_ids = bad

    with pytest.raises(ValidationError, match="max_linked_ids"):
        async with init(Bad):
            pass
