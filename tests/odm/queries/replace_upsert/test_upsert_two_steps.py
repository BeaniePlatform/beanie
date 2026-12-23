"""An upsert with sort, skip or limit runs in two steps (read the ids, write by
them): it changes the selected documents and inserts nothing, and it inserts
`on_insert` only when the selection is empty (docs/odm/update.md, "Insert if
nothing matches")."""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature

CHANGED = {"$set": {"tag": "x"}}


class Step(Document):
    rank: int
    tag: str = "a"


@pytest.fixture
async def rows():
    async with init(Step) as database:
        await Step.insert_many([Step(rank=i) for i in range(6)])
        yield database


async def tags() -> dict[int, str]:
    return {item.rank: item.tag for item in await Step.find_all().to_list()}


async def test_upsert_changes_the_selected_documents_and_inserts_nothing(rows):
    await (
        Step.find(Step.tag == "a")
        .sort("rank")
        .limit(2)
        .upsert(CHANGED, on_insert=Step(rank=99, tag="new"))
    )
    found = await tags()
    assert {rank for rank, tag in found.items() if tag == "x"} == {0, 1}
    assert 99 not in found


async def test_upsert_inserts_when_the_selection_is_empty(rows):
    await (
        Step.find(Step.tag == "a")
        .skip(10)
        .upsert(CHANGED, on_insert=Step(rank=99, tag="new"))
    )
    assert (await tags())[99] == "new"
