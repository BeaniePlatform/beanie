"""docs/odm/relations.md, "Overriding save, insert, replace, delete or restore": the example
of the page, with the result that it promises."""

import pytest

from beanie import Document
from beanie.actions import Save, before_event
from beanie.fields import Link, WriteRules

AUDIT: list[str] = []


class OhChild(Document):
    name: str

    class Settings:
        name = "doc_oh_child"

    @before_event(Save)
    def audit(self):
        AUDIT.append(self.name)


class OhParent(Document):
    child: Link[OhChild]

    class Settings:
        name = "doc_oh_parent"


async def test_the_hook_runs_for_a_direct_save_and_for_a_linked_document(
    fresh,
):
    await fresh(OhChild, OhParent)
    AUDIT.clear()
    child = await OhChild(name="a").insert()
    await child.save()
    assert AUDIT == ["a"]
    AUDIT.clear()
    parent = await OhParent(child=child).insert()
    await parent.save(link_rule=WriteRules.WRITE)
    assert AUDIT == ["a"]


@pytest.fixture(autouse=True)
def _clean():
    AUDIT.clear()
