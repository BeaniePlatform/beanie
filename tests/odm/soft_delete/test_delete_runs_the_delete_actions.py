"""A soft delete fires the Delete actions, not Save or Update (row D9)."""

import pytest

from beanie import Document
from beanie.actions import (
    After,
    Before,
    Delete,
    Save,
    Update,
    after_event,
    before_event,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

log: list[str] = []


class SoftNote(Document):
    title: str = "x"

    @before_event(Delete)
    def before_delete(self) -> None:
        log.append("before_delete")

    @after_event(Delete)
    def after_delete(self) -> None:
        log.append("after_delete")

    @before_event(Save, Update)
    def before_save(self) -> None:
        log.append("before_save")

    @after_event(Save, Update)
    def after_save(self) -> None:
        log.append("after_save")

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(SoftNote) as database:
        log.clear()
        yield database
    log.clear()


async def test_soft_delete_fires_delete_actions_and_no_save_actions(database):
    document = await SoftNote().insert()
    log.clear()

    await document.delete()

    assert log == ["before_delete", "after_delete"]
    assert document.is_deleted()
    assert await SoftNote.get(document.id) is None


async def test_skip_actions_works_on_a_soft_delete(database):
    document = await SoftNote().insert()
    log.clear()

    await document.delete(skip_actions=[Before])
    assert log == ["after_delete"]

    other = await SoftNote().insert()
    log.clear()
    await other.delete(skip_actions=[After, "before_delete"])
    assert log == []


async def test_hard_delete_fires_delete_actions_once(database):
    document = await SoftNote().insert()
    log.clear()

    await document.delete(hard=True)

    assert log == ["before_delete", "after_delete"]
