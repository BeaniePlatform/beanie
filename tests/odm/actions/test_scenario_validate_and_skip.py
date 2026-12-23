"""Scenario tests for validate_on_save with ValidateOnSave hooks and
skip_actions / SkipActionsOn with linked writes (odm-core.md ODM-40, ODM-43)."""

from typing import Any

import pytest
from pydantic import ValidationError

from beanie import Document
from beanie.actions import (
    Before,
    Insert,
    SkipActionsOn,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.exceptions import QueryError
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.scenario

HOOK_LOG: list[str] = []


class ValidatedItem(Document):
    title: str
    quantity: int

    class Settings:
        validate_on_save = True

    @before_event(ValidateOnSave)
    def record_validate(self) -> None:
        HOOK_LOG.append(f"validate:{self.title}")


class Door(Document):
    label: str

    @before_event(Insert)
    def door_before_insert(self) -> None:
        HOOK_LOG.append(f"before-door:{self.label}")

    @after_event(Insert)
    def door_after_insert(self) -> None:
        HOOK_LOG.append(f"after-door:{self.label}")


class House(Document):
    name: str
    door: Link[Door]

    @before_event(Insert)
    def house_before_insert(self) -> None:
        HOOK_LOG.append(f"before-house:{self.name}")

    @after_event(Insert)
    def house_after_insert(self) -> None:
        HOOK_LOG.append(f"after-house:{self.name}")


async def test_validate_on_save_runs_hook_and_blocks_invalid_state() -> None:
    HOOK_LOG.clear()
    async with init(ValidatedItem):
        item = await ValidatedItem(title="widget", quantity=5).insert()
        assert HOOK_LOG == ["validate:widget"]

        item.quantity = 10
        await item.save()
        assert HOOK_LOG == ["validate:widget", "validate:widget"]

        bad_quantity: Any = "not-an-int"
        item.quantity = bad_quantity
        with pytest.raises(ValidationError):
            await item.save()

        assert HOOK_LOG == [
            "validate:widget",
            "validate:widget",
            "validate:widget",
        ]
        reloaded = await ValidatedItem.get(item.id)
        assert reloaded is not None
        assert reloaded.quantity == 10


async def test_skip_actions_skip_actions_on_and_unknown_hook_error() -> None:
    HOOK_LOG.clear()
    async with init(Door, House):
        house_skip_before = House(name="alpha", door=Door(label="front"))
        await house_skip_before.insert(
            link_rule=WriteRules.WRITE,
            skip_actions=[Before],
        )
        assert HOOK_LOG == [
            "before-door:front",
            "after-door:front",
            "after-house:alpha",
        ]

        HOOK_LOG.clear()
        house_skip_all = House(name="beta", door=Door(label="back"))
        await house_skip_all.insert(
            link_rule=WriteRules.WRITE,
            skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
        )
        assert HOOK_LOG == []
        assert await House.count() == 2
        assert await Door.count() == 2

        house_typo = House(name="gamma", door=Door(label="side"))
        with pytest.raises(QueryError) as caught:
            await house_typo.insert(
                link_rule=WriteRules.WRITE,
                skip_actions=["typo_hook"],
            )
        assert "typo_hook" in str(caught.value)
        assert caught.value.beanie_hint
        assert "house_before_insert" in caught.value.beanie_hint
        assert await House.count() == 2
