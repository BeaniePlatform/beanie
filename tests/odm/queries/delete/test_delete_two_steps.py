"""A delete with sort, skip or limit runs in two steps (read the ids, delete by
them); a soft delete marks only the selected documents; the collation of the
query is used by both steps and the one of the delete call wins (docs/odm/
delete.md)."""

import pytest
from pymongo.collation import Collation

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature

EN = Collation("en", strength=2)


class Step(Document):
    rank: int
    tag: str = "a"


class SoftStep(Document):
    rank: int

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def rows():
    async with init(Step, SoftStep) as database:
        await Step.insert_many([Step(rank=i) for i in range(6)])
        await SoftStep.insert_many([SoftStep(rank=i) for i in range(6)])
        yield database


async def tags() -> dict[int, str]:
    return {item.rank: item.tag for item in await Step.find_all().to_list()}


async def two_cased_rows() -> None:
    await Step(rank=20, tag="q").insert()
    await Step(rank=21, tag="Q").insert()


async def test_delete_removes_the_documents_that_sort_skip_and_limit_select(
    rows,
):
    await Step.find(Step.tag == "a").sort("-rank").skip(1).limit(2).delete()
    assert sorted(await tags()) == [0, 1, 2, 5]


async def test_a_soft_delete_marks_only_the_selected_documents(rows):
    await SoftStep.find().sort("rank").limit(2).delete()
    assert sorted(
        item.rank for item in await SoftStep.find_all().to_list()
    ) == [2, 3, 4, 5]


async def test_find_one_delete_takes_the_document_that_sort_and_skip_pick(
    rows,
):
    await Step.find_one(Step.tag == "a", sort=[("rank", 1)], skip=2).delete()
    assert sorted(await tags()) == [0, 1, 3, 4, 5]


async def test_the_collation_of_the_query_is_used_by_a_delete_in_two_steps(
    rows,
):
    await two_cased_rows()
    await (
        Step.find(Step.tag == "Q", collation=EN).sort("rank").limit(1).delete()
    )
    assert 20 not in await tags()
    assert 21 in await tags()


async def test_the_collation_of_a_delete_call_wins_over_the_one_of_the_query(
    rows,
):
    await two_cased_rows()
    result = (
        await Step.find(Step.tag == "Q", collation=EN)
        .sort("rank")
        .limit(1)
        .delete(collation=Collation("en", strength=3))
    )
    assert result is not None
    assert result.deleted_count == 0
    assert 20 in await tags()
