"""The cascade of another document deletes a linked document through the
library's own write, so an override of `delete()` of the linked class is not
called, and `init_beanie` warns once for each
override."""

from contextlib import AsyncExitStack

import pytest

from beanie import Document, DocumentConfig
from beanie.fields import DeleteRules, Link
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Kid(Document):
    n: int = 0

    async def delete(self, *args, **kwargs):
        CALLS.append("kid delete")
        return await super().delete(*args, **kwargs)


class Dad(Document):
    kid: Link[Kid]


class SoftKid(Document):
    n: int = 0

    beanie_config = DocumentConfig(use_soft_delete=True)

    async def restore(self, *args, **kwargs):
        CALLS.append("soft kid restore")
        return await super().restore(*args, **kwargs)


@pytest.fixture
async def database():
    CALLS.clear()
    async with AsyncExitStack() as stack:
        # init warns once for each overridden method
        with pytest.warns(UserWarning, match="overrides"):
            database = await stack.enter_async_context(init(Kid, Dad))
        yield database


async def test_a_cascade_delete_does_not_call_the_override_of_a_linked_class(
    database,
):
    kid = await Kid().insert()
    dad = await Dad(kid=kid).insert()
    dad = await Dad.get(dad.id, fetch_links=True)
    CALLS.clear()
    await dad.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == []
    assert await Kid.get(kid.id) is None


async def test_the_override_runs_when_it_is_called_directly(database):
    kid = await Kid().insert()
    CALLS.clear()
    await kid.delete()
    assert CALLS == ["kid delete"]


async def test_init_warns_for_an_overridden_delete_and_restore(database):
    with pytest.warns(UserWarning, match="Kid overrides delete") as record:
        async with init(Kid):
            pass
    message = str(record[0].message)
    assert "@before_event(Delete)" in message
    assert "DeleteRules.DELETE_LINKS" in message
    with pytest.warns(
        UserWarning, match="SoftKid overrides restore"
    ) as record:
        async with init(SoftKid):
            pass
    message = str(record[0].message)
    assert "@before_event(Restore)" in message
    assert "RestoreRules.RESTORE_LINKS" in message
