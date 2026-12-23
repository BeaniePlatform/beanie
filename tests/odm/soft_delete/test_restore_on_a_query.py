"""`find(..., with_deleted=True).restore()` clears the mark of every deleted
document that matches, in one update (rows D24, D25)."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Memo(Document):
    text: str
    tag: str = "x"

    class Settings:
        use_soft_delete = True


class Pebble(Document):
    name: str


@pytest.fixture
async def database():
    async with init(Memo, Pebble) as database:
        yield database


@pytest.fixture
async def memos(database):
    for text, tag in [("a", "old"), ("b", "old"), ("c", "new")]:
        await Memo(text=text, tag=tag).insert()
    await Memo.find(Memo.tag == "old").delete()
    await Memo.find(Memo.text == "c").delete()


async def _live() -> list[str]:
    return sorted(m.text for m in await Memo.find_all().to_list())


async def test_restore_on_a_query_brings_back_the_matching_documents(
    database, memos
):
    assert await _live() == []
    result = await Memo.find(Memo.tag == "old", with_deleted=True).restore()
    assert result.modified_count == 2
    assert await _live() == ["a", "b"]


async def test_restore_counts_only_the_documents_that_were_deleted(
    database, memos
):
    await Memo(text="live", tag="old").insert()
    result = await Memo.find(Memo.tag == "old", with_deleted=True).restore()
    assert result.modified_count == 2
    assert result.matched_count == 2


async def test_restore_of_everything(database, memos):
    result = await Memo.find_all(with_deleted=True).restore()
    assert result.modified_count == 3
    assert await _live() == ["a", "b", "c"]


async def test_restore_on_find_one_restores_one_document(database, memos):
    result = await Memo.find_one(
        Memo.tag == "old", with_deleted=True
    ).restore()
    assert result.modified_count == 1
    assert len(await _live()) == 1


def test_a_query_that_hides_deleted_documents_cannot_restore(database):
    with pytest.raises(QueryError, match=r"with_deleted=True"):
        Memo.find(Memo.tag == "old").restore()
    with pytest.raises(QueryError, match=r"with_deleted=True"):
        Memo.find_one(Memo.tag == "old").restore()
