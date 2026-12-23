"""A local change that the stored document cannot take is an
`ApplyChangesError` with the original error as its cause, never a bare
ValueError or ValidationError; the document stays as it was (all or nothing).

The hint names the cause: a value the field refuses (frozen, or it fails
validation) and a stored value of another shape have each their own."""

from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from beanie import Document
from beanie.documents import MergeStrategy
from beanie.exceptions import ApplyChangesError, StateError
from tests.support.database import init

pytestmark = pytest.mark.contract

FROZEN_HINT = (
    "The field is frozen, so the local value cannot be put on it. Use "
    "refresh(merge_strategy=MergeStrategy.REMOTE) to take the stored "
    "values (local changes are lost), or set the field back to the stored "
    "value."
)
INVALID_HINT = (
    "The local value fails the validation of the field. Use "
    "refresh(merge_strategy=MergeStrategy.REMOTE) to take the stored "
    "values (local changes are lost), or change the local value to one the "
    "field accepts."
)
SHAPE_HINT = (
    "The stored value has another shape than the local one. Use "
    "refresh(merge_strategy=MergeStrategy.REMOTE) to take the stored values "
    "(local changes are lost), or fix the field and refresh again."
)


class Wheel(BaseModel):
    spokes: int


class Sail(BaseModel):
    area: int


class Dial(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    reading: int = 0


class Widget(Document):
    part: Wheel | Sail = Wheel(spokes=0)
    spare: Wheel | None = None
    dial: Dial = Dial()
    serial: int = Field(default=1, frozen=True)

    class Settings:
        use_state_management = True


class Record(Document):
    title: str = "n"
    amount: int = 0
    data: dict[str, Any] = {}

    class Settings:
        use_state_management = True
        state_management_save_previous = True


@pytest.fixture
async def database():
    async with init(Widget, Record) as database:
        yield database


async def test_a_failed_local_merge_leaves_the_document_as_it_was(database):
    stored = await Record(data={"a": {"b": 1}}, title="x").insert()
    local = await Record.get(stored.id)
    local.data["a"]["b"] = {"deep": 1}
    local.title = "mine"
    stored.data = {"a": "plain"}
    stored.amount = 5
    await stored.save()
    fields = local.model_dump()
    saved = local.beanie_state.saved_state
    previous = local.beanie_state.previous_saved_state
    with pytest.raises(ApplyChangesError):
        await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.model_dump() == fields
    assert local.amount == 0
    assert local.beanie_state.saved_state == saved
    assert local.beanie_state.previous_saved_state == previous


async def test_a_field_the_stored_member_of_a_union_lacks_is_an_apply_changes_error(
    database,
):
    stored = await Widget().insert()
    local = await Widget.get(stored.id)
    local.part.spokes = 5
    stored.part = Sail(area=1)
    await stored.save()
    with pytest.raises(ApplyChangesError) as caught:
        await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert isinstance(caught.value.__cause__, ValueError)
    assert not isinstance(caught.value, ValueError)
    assert isinstance(caught.value, StateError)
    assert "spokes" in str(caught.value)
    assert caught.value.beanie_hint == SHAPE_HINT


async def test_a_local_change_inside_a_value_that_is_none_in_the_database_cannot_be_applied(
    database,
):
    stored = await Widget(spare=Wheel(spokes=1)).insert()
    local = await Widget.get(stored.id)
    local.spare.spokes = 5
    stored.spare = None
    await stored.save()
    with pytest.raises(ApplyChangesError) as caught:
        await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert isinstance(caught.value.__cause__, AttributeError)
    assert caught.value.beanie_hint == SHAPE_HINT


async def test_a_frozen_field_is_an_apply_changes_error(database):
    stored = await Widget().insert()
    local = await Widget.get(stored.id)
    local.__dict__["serial"] = 2
    with pytest.raises(ApplyChangesError) as caught:
        await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert isinstance(caught.value.__cause__, ValidationError)
    assert caught.value.beanie_hint == FROZEN_HINT


async def test_a_failed_assignment_validation_keeps_the_original_as_cause(
    database,
):
    stored = await Widget().insert()
    local = await Widget.get(stored.id)
    local.dial.__dict__["reading"] = "not a number"
    with pytest.raises(ApplyChangesError) as caught:
        await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert isinstance(caught.value.__cause__, ValidationError)
    assert caught.value.beanie_hint == INVALID_HINT
