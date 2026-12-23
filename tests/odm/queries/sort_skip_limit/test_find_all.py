"""`all()` is `find_all()` under a second name; a projection model given by
position raises at once and the keyword works (docs/odm/find.md, "All
documents")."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Entry(Document):
    number: int = 0


class EntryView(BaseModel):
    number: int = 0


@pytest.fixture
async def database():
    async with init(Entry) as database:
        yield database


def test_all_is_find_all(database):
    assert Entry.all.__func__ is Entry.find_all.__func__


def test_a_projection_model_given_by_position_raises_at_once(database):
    with pytest.raises(TypeError):
        Entry.all(EntryView)
    with pytest.raises(TypeError):
        Entry.find_all(EntryView)
    with pytest.raises(QueryError) as caught:
        Entry.all(skip=EntryView)
    text = str(caught.value)
    assert "projection_model" in text
    assert "keyword" in text


async def test_the_keyword_form_still_works(database):
    await Entry.insert_many([Entry(number=n) for n in range(4)])

    views = await Entry.all(projection_model=EntryView).to_list()
    skipped = await Entry.all(skip=1, limit=2).to_list()

    assert all(isinstance(view, EntryView) for view in views)
    assert len(views) == 4
    assert len(skipped) == 2
