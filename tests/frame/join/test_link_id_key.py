"""One rule for find and Frame (docs/frame/join.md "Links"): the string key
`lock._id`, where `lock` is a link, is the key of the stored reference
(`lock.$id`) when the link is not opened, and stays `lock._id` when the link is
opened (the row then holds the linked document). Only the whole segment `_id`
that follows a link is rewritten."""

import pytest

from beanie import Document
from beanie.fields import Link
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Lock(Document):
    code: int


class Window(Document):
    width: int
    height: int
    lock: Link[Lock] | None = None


@pytest.fixture
async def database():
    async with init(Lock, Window) as database:
        yield database


def match(frame):
    return [s for s in frame.get_aggregation_pipeline() if "$match" in s][-1][
        "$match"
    ]


def test_a_frame_without_links_reads_the_id_of_the_stored_reference(database):
    frame = Frame(Window, links=False).filter({"lock._id": 1})
    assert match(frame) == {"lock.$id": 1}


def test_the_rewrite_goes_inside_and_or_nor(database):
    frame = Frame(Window, links=False).filter(
        {"$or": [{"lock._id": 1}, {"$and": [{"lock._id": 2}, {"width": 3}]}]}
    )
    assert match(frame) == {
        "$or": [{"lock.$id": 1}, {"$and": [{"lock.$id": 2}, {"width": 3}]}]
    }


async def test_a_frame_without_links_finds_the_row_by_the_id(database):
    first = await Lock(code=7).insert()
    second = await Lock(code=8).insert()
    await Window(width=1, height=2, lock=first).insert()
    await Window(width=3, height=4, lock=second).insert()
    frame = Frame(Window, links=False).filter({"lock._id": first.id})
    assert [row["width"] for row in await frame.to_list()] == [1]
