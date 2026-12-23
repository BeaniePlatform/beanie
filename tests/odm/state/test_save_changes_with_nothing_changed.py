"""`save_changes()` on a document with nothing changed does nothing: no write
goes out and the `SaveChanges` hooks do not run either."""

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.actions import SaveChanges, after_event, before_event
from tests.support.database import init

pytestmark = pytest.mark.feature

log: list[str] = []
commands: list[str] = []


class Listener(monitoring.CommandListener):
    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name in ("update", "findAndModify"):
            commands.append(event.command_name)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


monitoring.register(Listener())


class Receipt(Document):
    shop: str = "corner"
    total: int = 0

    class Settings:
        use_state_management = True

    @before_event(SaveChanges)
    def note_before(self):
        log.append("before")

    @after_event(SaveChanges)
    def note_after(self):
        log.append("after")


@pytest.fixture
async def database():
    log.clear()
    commands.clear()
    async with init(Receipt) as database:
        yield database


async def test_a_clean_document_runs_no_hook_and_sends_no_write(database):
    receipt = await Receipt().insert()
    commands.clear()

    assert receipt.beanie_state.is_changed is False
    assert await receipt.save_changes() is None

    assert log == []
    assert commands == []


async def test_a_loaded_document_that_was_not_edited_runs_no_hook(database):
    stored = await Receipt().insert()
    receipt = await Receipt.get(stored.id)

    await receipt.save_changes()

    assert log == []


async def test_an_edit_runs_the_hooks_once_and_writes(database):
    receipt = await Receipt().insert()
    commands.clear()
    receipt.total = 5

    await receipt.save_changes()

    assert log == ["before", "after"]
    assert len(commands) == 1
    assert (await Receipt.get(receipt.id)).total == 5


async def test_the_second_call_after_a_write_runs_no_hook(database):
    receipt = await Receipt().insert()
    receipt.total = 5
    await receipt.save_changes()
    log.clear()

    await receipt.save_changes()

    assert log == []


async def test_an_edit_undone_by_hand_runs_no_hook(database):
    receipt = await Receipt().insert()
    receipt.total = 5
    receipt.total = 0

    await receipt.save_changes()

    assert log == []


async def test_a_clean_document_still_refuses_on_conflict(database):
    receipt = await Receipt().insert()
    assert receipt.beanie_state.is_changed is False

    with pytest.raises(
        TypeError, match="unexpected keyword argument 'on_conflict'"
    ) as caught:
        await receipt.save_changes(on_conflict="RAISE")

    assert type(caught.value) is TypeError
    assert log == []


async def test_a_clean_document_still_refuses_an_unknown_argument(database):
    receipt = await Receipt().insert()
    assert receipt.beanie_state.is_changed is False

    with pytest.raises(
        TypeError, match="unexpected keyword argument 'colour'"
    ) as caught:
        await receipt.save_changes(colour="red")

    assert type(caught.value) is TypeError
    assert log == []


async def test_a_bad_argument_is_refused_before_the_state_of_an_unsaved_document(
    database,
):
    receipt = Receipt()

    with pytest.raises(
        TypeError, match="unexpected keyword argument 'colour'"
    ) as caught_colour:
        await receipt.save_changes(colour="red")
    assert type(caught_colour.value) is TypeError
    with pytest.raises(
        TypeError, match="unexpected keyword argument 'on_conflict'"
    ) as caught_conflict:
        await receipt.save_changes(on_conflict="RAISE")
    assert type(caught_conflict.value) is TypeError
