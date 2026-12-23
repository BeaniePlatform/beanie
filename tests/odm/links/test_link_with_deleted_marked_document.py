"""A marked (soft deleted) document is found with `with_deleted=True` and
hidden without it, by `find_one`, `get`, `first_or_none`, `to_list` and a
projection, with and without `fetch_links`. A live document is found by every
call. A link to a marked target is loaded only with `with_deleted=True`;
without it the place of the list keeps the Link."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Mark(Document):
    text: str = ""

    class Settings:
        use_soft_delete = True


class Memo(Document):
    title: str = ""
    main: Link[Mark] | None = None
    extra: list[Link[Mark]] = Field(default_factory=list)

    class Settings:
        use_soft_delete = True


class MemoView(BaseModel):
    title: str = ""
    main: Link[Mark] | Mark | None = None


@pytest.fixture
async def database():
    async with init(Mark, Memo) as database:
        yield database


async def make_memo(marked: bool):
    first = await Mark(text="one").insert()
    second = await Mark(text="two").insert()
    memo = await Memo(title="m", main=first, extra=[first, second]).insert()
    if marked:
        await memo.delete()
    return memo


def assert_links_fetched(memo):
    assert isinstance(memo.main, Mark)
    assert memo.main.text == "one"
    assert [m.text for m in memo.extra] == ["one", "two"]
    assert all(isinstance(m, Mark) for m in memo.extra)


# The marked document


@pytest.mark.parametrize("fetch_links", [False, True])
async def test_without_with_deleted_a_marked_document_is_hidden(
    database, fetch_links
):
    memo = await make_memo(marked=True)

    assert (
        await Memo.find_one(Memo.id == memo.id, fetch_links=fetch_links)
        is None
    )
    assert await Memo.get(memo.id, fetch_links=fetch_links) is None
    assert (
        await Memo.find_one(
            Memo.id == memo.id, with_deleted=False, fetch_links=fetch_links
        )
        is None
    )


async def test_find_one_with_deleted_finds_it_without_fetch_links(database):
    memo = await make_memo(marked=True)

    found = await Memo.find_one(Memo.id == memo.id, with_deleted=True)

    assert found is not None
    assert found.beanie_state.deleted_at is not None


async def test_find_one_with_deleted_and_fetch_links_finds_it(database):
    memo = await make_memo(marked=True)

    found = await Memo.find_one(
        Memo.id == memo.id, with_deleted=True, fetch_links=True
    )

    assert found is not None
    assert found.beanie_state.deleted_at is not None
    assert_links_fetched(found)


async def test_get_with_deleted_finds_it_with_and_without_links(database):
    memo = await make_memo(marked=True)

    plain = await Memo.get(memo.id, with_deleted=True)
    fetched = await Memo.get(memo.id, with_deleted=True, fetch_links=True)

    assert plain is not None
    assert fetched is not None
    assert fetched.beanie_state.deleted_at is not None
    assert_links_fetched(fetched)


async def test_get_without_with_deleted_hides_it_with_links(database):
    memo = await make_memo(marked=True)

    assert (
        await Memo.get(memo.id, with_deleted=False, fetch_links=True) is None
    )


@pytest.mark.parametrize("fetch_links", [False, True])
async def test_a_projection_model_finds_a_marked_document(
    database, fetch_links
):
    memo = await make_memo(marked=True)

    by_argument = await Memo.find_one(
        Memo.id == memo.id,
        with_deleted=True,
        fetch_links=fetch_links,
        projection_model=MemoView,
    )
    by_project = await Memo.find_one(
        Memo.id == memo.id, with_deleted=True, fetch_links=fetch_links
    ).project(MemoView)

    for found in (by_argument, by_project):
        assert isinstance(found, MemoView)
        assert found.title == "m"


async def test_a_projection_with_fetch_links_loads_the_link(database):
    memo = await make_memo(marked=True)

    found = await Memo.find_one(
        Memo.id == memo.id,
        with_deleted=True,
        fetch_links=True,
        projection_model=MemoView,
    )

    assert isinstance(found.main, Mark)


async def test_find_first_or_none_and_to_list_find_it_already(database):
    memo = await make_memo(marked=True)

    for fetch_links in (False, True):
        first = await Memo.find(
            Memo.id == memo.id, with_deleted=True, fetch_links=fetch_links
        ).first_or_none()
        listed = await Memo.find(
            Memo.id == memo.id, with_deleted=True, fetch_links=fetch_links
        ).to_list()
        assert first is not None
        assert len(listed) == 1


# A live document and the links of a live document


@pytest.mark.parametrize("with_deleted", [False, True])
@pytest.mark.parametrize("fetch_links", [False, True])
async def test_a_live_document_is_found_by_every_call(
    database, with_deleted, fetch_links
):
    memo = await make_memo(marked=False)

    found_one = await Memo.find_one(
        Memo.id == memo.id, with_deleted=with_deleted, fetch_links=fetch_links
    )
    found_get = await Memo.get(
        memo.id, with_deleted=with_deleted, fetch_links=fetch_links
    )
    first = await Memo.find(
        Memo.id == memo.id, with_deleted=with_deleted, fetch_links=fetch_links
    ).first_or_none()
    listed = await Memo.find(
        Memo.id == memo.id, with_deleted=with_deleted, fetch_links=fetch_links
    ).to_list()

    assert found_one is not None
    assert found_get is not None
    assert first is not None
    assert len(listed) == 1
    if fetch_links:
        assert_links_fetched(found_one)
        assert_links_fetched(found_get)


@pytest.mark.parametrize("with_deleted", [False, True])
async def test_a_link_to_a_marked_document_follows_with_deleted(
    database, with_deleted
):
    # decision 134 and #573: a marked target is loaded only with
    # with_deleted=True; without it the place of the list keeps the Link
    memo = await make_memo(marked=False)
    second = await Mark.find_one(Mark.text == "two")
    await second.delete()

    found_one = await Memo.find_one(
        Memo.id == memo.id, with_deleted=with_deleted, fetch_links=True
    )
    found_get = await Memo.get(
        memo.id, with_deleted=with_deleted, fetch_links=True
    )
    first = await Memo.find(
        Memo.id == memo.id, with_deleted=with_deleted, fetch_links=True
    ).first_or_none()
    listed = await Memo.find(
        Memo.id == memo.id, with_deleted=with_deleted, fetch_links=True
    ).to_list()

    for found in (found_one, found_get, first, listed[0]):
        assert isinstance(found.main, Mark)
        assert found.main.text == "one"
        assert isinstance(found.extra[0], Mark)
        assert found.extra[0].text == "one"
        if with_deleted:
            assert isinstance(found.extra[1], Mark)
            assert found.extra[1].text == "two"
        else:
            assert isinstance(found.extra[1], Link)
            assert found.extra[1].ref.id == second.id
