"""Saving with WRITE a document that links to a document with a field named
`ref` (row L7): the field of the target must not be taken for the reference
of the link."""

import pytest

from beanie import Document
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Leaf(Document):
    ref: str
    size: int = 0


class Branch(Document):
    name: str
    leaf: Link[Leaf]
    leaves: list[Link[Leaf]] = []


@pytest.fixture
async def database():
    async with init(Leaf, Branch) as database:
        yield database


async def test_save_with_a_linked_document_that_has_a_field_named_ref(
    database,
):
    first = Leaf(ref="first")
    second = Leaf(ref="second", size=2)
    branch = Branch(name="b", leaf=first, leaves=[first, second])
    await branch.insert(link_rule=WriteRules.WRITE)

    branch.name = "renamed"
    branch.leaf = second
    branch.leaves = [second]
    await branch.save(link_rule=WriteRules.WRITE)

    stored = await Branch.get(branch.id)
    assert stored is not None
    assert stored.name == "renamed"
    assert stored.leaf.ref.id == second.id
    assert [link.ref.id for link in stored.leaves] == [second.id]
