"""`find_all(fetch_links=True)` fetches the linked documents (BEANI-783):
the page of find says so, and this is the run that shows it."""

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init


class Writer(Document):
    name: str

    class Settings:
        name = "g783_writers"


class Novel(Document):
    title: str
    writer: Link[Writer]

    class Settings:
        name = "g783_novels"


@pytest.fixture
async def novels():
    async with init(Writer, Novel):
        writer = await Writer(name="Ada").insert()
        await Novel(title="Notes", writer=writer).insert()
        yield


async def test_find_all_with_fetch_links_fetches_the_linked_document(novels):
    [novel] = await Novel.find_all(fetch_links=True).to_list()
    assert isinstance(novel.writer, Writer)
    assert novel.writer.name == "Ada"
