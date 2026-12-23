"""`save()` runs the Save actions and never the Update actions, for a new and
for a stored document."""

import pytest

from beanie import Document
from beanie.actions import Insert, Save, Update, after_event, before_event
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Ticket(Document):
    name: str = ""

    @before_event(Save)
    def before_save(self):
        CALLS.append("before_save")

    @after_event(Save)
    def after_save(self):
        CALLS.append("after_save")

    @before_event(Update)
    def before_update(self):
        CALLS.append("before_update")

    @after_event(Update)
    def after_update(self):
        CALLS.append("after_update")

    @before_event(Insert)
    def before_insert(self):
        CALLS.append("before_insert")

    @after_event(Insert)
    def after_insert(self):
        CALLS.append("after_insert")


@pytest.fixture
async def database():
    async with init(Ticket) as database:
        CALLS.clear()
        yield database
    CALLS.clear()


async def test_save_of_a_new_document_runs_save_hooks_and_no_update_hook(
    database,
):
    # save() runs the Save event, never the Update event (issue 791)
    await Ticket(name="a").save()

    assert CALLS == ["before_save", "after_save"]


async def test_a_stored_document_fires_the_same_hooks(database):
    ticket = await Ticket(name="a").insert()
    CALLS.clear()

    await ticket.save()

    assert CALLS == ["before_save", "after_save"]
