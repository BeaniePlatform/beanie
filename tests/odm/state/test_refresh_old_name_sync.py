"""The 2.x name `sync()` is the old name of `refresh()`: same arguments, same
work, a DeprecationWarning that points at the line of the caller."""

import inspect
import warnings

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.contract


class Ticket(Document):
    title: str = ""
    hits: int = 0

    class Settings:
        use_state_management = True


@pytest.fixture
async def ticket():
    async with init(Ticket):
        yield await Ticket(title="a", hits=1).insert()


async def test_sync_still_works_and_warns_at_the_line_of_the_caller(ticket):
    await Ticket.find_one(Ticket.id == ticket.id).update(
        {"$set": {"title": "stored"}}
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        line = inspect.stack()[0].lineno + 1
        await ticket.sync()
    own = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert [str(w.message) for w in own] == [
        "Document.sync() is deprecated, use Document.refresh(). "
        "It will be removed in a future release."
    ]
    assert own[0].filename == __file__
    assert own[0].lineno == line
    assert ticket.title == "stored"
