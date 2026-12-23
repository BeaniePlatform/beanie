"""`restore` of a marked owner, `delete` of an owner that is marked deleted
already and `restore` of an owner that is not marked handle the linked documents, and
`SkipActionsOn.OWNER_AND_LINKS` skips the actions of those links."""

import pytest

from beanie import Document
from beanie.actions import Delete, Restore, SkipActionsOn, before_event
from beanie.fields import DeleteRules, Link, RestoreRules, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract

CALLS: list[str] = []


class Branch(Document):
    name: str = ""

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def before_delete(self):
        CALLS.append("delete branch")

    @before_event(Restore)
    def before_restore(self):
        CALLS.append("restore branch")


class Trunk(Document):
    name: str = ""
    branch: Link[Branch] | None = None

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def ready():
    async with init(Branch, Trunk):
        CALLS.clear()
        yield


async def marked_trunk() -> Trunk:
    trunk = Trunk(name="t", branch=Branch(name="b"))
    await trunk.insert(link_rule=WriteRules.WRITE)
    await trunk.delete(link_rule=DeleteRules.DO_NOTHING)
    trunk = await Trunk.get(trunk.id, fetch_links=True, with_deleted=True)
    CALLS.clear()
    return trunk


async def whole_trunk() -> Trunk:
    trunk = Trunk(name="t", branch=Branch(name="b"))
    await trunk.insert(link_rule=WriteRules.WRITE)
    await trunk.delete(link_rule=DeleteRules.DELETE_LINKS)
    await trunk.restore(link_rule=RestoreRules.DO_NOTHING)
    trunk = await Trunk.get(trunk.id, fetch_links=True, with_deleted=True)
    CALLS.clear()
    return trunk


async def test_delete_of_a_marked_owner_runs_the_hooks_of_its_links(ready):
    trunk = await marked_trunk()
    await trunk.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == ["delete branch"]


async def test_delete_of_a_marked_owner_skips_the_hooks_of_its_links(ready):
    trunk = await marked_trunk()
    await trunk.delete(
        link_rule=DeleteRules.DELETE_LINKS,
        skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
    )
    assert CALLS == []


async def test_restore_of_an_unmarked_owner_runs_the_hooks_of_its_links(ready):
    trunk = await whole_trunk()
    await trunk.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert CALLS == ["restore branch"]


async def test_restore_of_an_unmarked_owner_skips_the_hooks_of_its_links(
    ready,
):
    trunk = await whole_trunk()
    await trunk.restore(
        link_rule=RestoreRules.RESTORE_LINKS,
        skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
    )
    assert CALLS == []


async def test_restore_of_a_marked_owner_runs_the_hooks_of_its_links(ready):
    trunk = Trunk(name="t", branch=Branch(name="b"))
    await trunk.insert(link_rule=WriteRules.WRITE)
    await trunk.delete(link_rule=DeleteRules.DELETE_LINKS)
    CALLS.clear()
    await trunk.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert CALLS == ["restore branch"]


async def test_restore_of_a_marked_owner_skips_the_hooks_of_its_links(ready):
    trunk = Trunk(name="t", branch=Branch(name="b"))
    await trunk.insert(link_rule=WriteRules.WRITE)
    await trunk.delete(link_rule=DeleteRules.DELETE_LINKS)
    CALLS.clear()
    await trunk.restore(
        link_rule=RestoreRules.RESTORE_LINKS,
        skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
    )
    assert CALLS == []
