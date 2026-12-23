"""The cascade of another document restores a linked document through the
library's own write, so an override of `restore()` of the linked class is
not called, and `init_beanie` warns once for each override (row LO4)."""

import pytest

from beanie import Document
from beanie.fields import DeleteRules, Link, RestoreRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class SoftKid(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True

    async def restore(self, *args, **kwargs):
        CALLS.append("soft kid restore")
        return await super().restore(*args, **kwargs)


class SoftDad(Document):
    kid: Link[SoftKid]

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    CALLS.clear()
    # init warns once for each overridden method
    with pytest.warns(UserWarning, match="overrides"):
        async with init(SoftKid, SoftDad) as database:
            yield database


async def test_a_cascade_restore_does_not_call_the_override_of_a_linked_class(
    database,
):
    kid = await SoftKid().insert()
    dad = await SoftDad(kid=kid).insert()
    dad = await SoftDad.get(dad.id, fetch_links=True)
    await dad.delete(link_rule=DeleteRules.DELETE_LINKS)
    dad = await SoftDad.get(dad.id, fetch_links=True, with_deleted=True)
    CALLS.clear()
    await dad.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert CALLS == []
    assert await SoftKid.get(kid.id) is not None
