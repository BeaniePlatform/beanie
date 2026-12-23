"""A write that finds nothing to do (`save_changes` of an unchanged document,
`restore` of a document that is not deleted, `delete` of a document that is
deleted already) still refuses a name in `skip_actions` that no action of the
class has, like every other write."""

import pytest

from beanie import Document
from beanie.actions import Restore, SaveChanges, before_event
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.contract


class Page(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True
        use_state_management = True

    @before_event(SaveChanges, Restore)
    def stamp(self):
        pass


@pytest.fixture
async def ready():
    async with init(Page):
        yield


REFUSAL = "skip_actions names 'nope', which is neither a direction nor a hook of Page"


async def test_save_changes_of_an_unchanged_document_refuses_the_name(ready):
    page = await Page(n=1).insert()
    with pytest.raises(QueryError) as caught:
        await page.save_changes(skip_actions=["nope"])
    assert str(caught.value) == REFUSAL


async def test_restore_of_a_document_that_is_not_deleted_refuses_the_name(
    ready,
):
    page = await Page(n=1).insert()
    with pytest.raises(QueryError) as caught:
        await page.restore(skip_actions=["nope"])
    assert str(caught.value) == REFUSAL


async def test_delete_of_a_deleted_document_refuses_the_name(ready):
    page = await Page(n=1).insert()
    await page.delete()
    with pytest.raises(QueryError) as caught:
        await page.delete(skip_actions=["nope"])
    assert str(caught.value) == REFUSAL
