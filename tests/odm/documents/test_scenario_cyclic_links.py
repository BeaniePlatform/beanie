"""Scenario test for mutually linked cyclic documents with bounded
nesting_depth fetch and cascade DELETE_LINKS (odm-core.md ODM-80)."""

from __future__ import annotations

import pytest

from beanie import Document
from beanie.fields import DeleteRules, Link
from tests.support.database import init

pytestmark = pytest.mark.scenario


class LeftNode(Document):
    label: str
    partner: Link[RightNode] | None = None


class RightNode(Document):
    label: str
    partner: Link[LeftNode] | None = None


LeftNode.model_rebuild()
RightNode.model_rebuild()


async def test_cyclic_links_bounded_fetch_and_cascade_delete() -> None:
    async with init(LeftNode, RightNode):
        left = await LeftNode(label="left").insert()
        right = await RightNode(label="right", partner=left).insert()
        left.partner = right
        await left.save()

        loaded = await LeftNode.find_one(
            LeftNode.id == left.id,
            fetch_links=True,
            nesting_depth=2,
        )
        assert loaded is not None
        assert isinstance(loaded.partner, RightNode)
        assert loaded.partner.label == "right"
        assert isinstance(loaded.partner.partner, LeftNode)
        assert loaded.partner.partner.id == left.id

        await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
        assert await LeftNode.count() == 0
        assert await RightNode.count() == 0
