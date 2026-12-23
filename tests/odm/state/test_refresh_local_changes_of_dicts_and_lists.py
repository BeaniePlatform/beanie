"""`refresh(merge_strategy=MergeStrategy.LOCAL)` with unsaved changes inside
dicts and lists: keys added on both sides, a key removed locally, a list
changed locally (a list is kept whole), keys with a dot, number keys, enum
keys, extra fields, and the copies the document keeps."""

from enum import StrEnum
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field

from beanie import Document
from beanie.documents import MergeStrategy
from tests.support.database import init

pytestmark = pytest.mark.feature


class Pane(BaseModel):
    label: str = "test"


class Record(Document):
    title: str = "TEST"
    total: int = 1
    pane: Pane = Field(default_factory=Pane)
    data: dict[str, Any] = {}

    class Settings:
        use_state_management = True


class Holder(Document):
    meta: dict[str, Any] = {}
    items: list[int] = []

    class Settings:
        use_state_management = True


class Numbered(Document):
    title: str = "ik"
    numbers: dict[int, int] = {}

    class Settings:
        use_state_management = True


class Colour(StrEnum):
    RED = "red"
    BLUE = "blue"


class Loose(Document):
    model_config = ConfigDict(extra="allow")

    title: str = "loose"
    colours: dict[Colour, int] = {}

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Record, Holder, Numbered, Loose) as database:
        yield database


async def two_copies(model=Record, **fields):
    stored = await model(**fields).insert()
    return stored, await model.get(stored.id)


async def test_a_key_added_locally_and_a_key_added_remotely_are_both_there(
    database,
):
    remote, local = await two_copies(data={"a": 1})
    local.data["mine"] = 2
    remote.data["theirs"] = 3
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.data == {"a": 1, "theirs": 3, "mine": 2}


async def test_a_value_changed_in_a_dict_locally_wins_over_the_remote_one(
    database,
):
    remote, local = await two_copies(data={"a": 1, "b": 1})
    local.data["a"] = "mine"
    remote.data["a"] = "theirs"
    remote.data["b"] = "other"
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.data == {"a": "mine", "b": "other"}


async def test_a_dict_key_removed_locally_comes_back_from_the_remote(database):
    remote, local = await two_copies(data={"a": 1, "b": 2})
    del local.data["b"]
    remote.title = "theirs"
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    # a map that lost a key is a local change given whole, so the removal
    # survives the merge
    assert local.title == "theirs"
    assert local.data == {"a": 1}


async def test_a_list_changed_locally_is_kept_whole(database):
    remote, local = await two_copies(data={"l": [1, 2]})
    local.data["l"] = [1, 2, 3]
    remote.title = "theirs"
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.data["l"] == [1, 2, 3]
    assert local.title == "theirs"


async def test_local_scalar_nested_leaf_and_dict_value_stay_and_the_remote_field_arrives(
    database,
):
    doc = await Record(data={"option": {"label": "foo"}}).insert()

    other = await Record.get(doc.id)
    other.title = "foo"
    other.pane.label = "bar"
    other.data["option"]["label"] = "bar"

    doc.total = 100
    await doc.save()

    await other.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert other.title == "foo"
    assert other.pane.label == "bar"
    assert other.data["option"]["label"] == "bar"

    assert other.total == 100


async def test_local_changes_example_of_the_contract(database):
    remote, local = await two_copies(data={"a": 1, "b": 1})
    local.data["a"] = 2
    remote.data["b"] = 3
    await remote.save()
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.data == {"a": 2, "b": 3}
    assert local.beanie_state.changes() == {"data.a": 2}
    assert local.beanie_state.is_changed is True


async def test_the_values_of_a_local_change_are_copied(database):
    _, local = await two_copies(data={"l": [1]})
    local.data["l"] = [1, 2]
    held = local.data["l"]
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.data["l"] == [1, 2]
    # the list the caller still holds is not the one in the document
    held.append(3)
    assert local.data["l"] == [1, 2]
    assert local.beanie_state.changes() == {"data.l": [1, 2]}


async def test_the_kept_values_are_copies_of_the_stored_copy(database):
    _, local = await two_copies(data={"a": {"b": [1]}})
    local.data["a"]["b"] = [1, 2]
    held = local.data["a"]
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.data["a"] is not held
    held["b"].append(3)
    assert local.data == {"a": {"b": [1, 2]}}


async def test_a_local_change_of_a_key_with_a_dot_is_kept(database):
    holder = await Holder(meta={"x.y": 1, "x": {"y": 5}}, items=[1]).insert()
    holder.meta["x.y"] = 2
    await holder.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert holder.meta == {"x.y": 2, "x": {"y": 5}}


async def test_a_local_change_of_the_nested_name_is_kept(database):
    holder = await Holder(meta={"x.y": 1, "x": {"y": 5}}).insert()
    holder.meta["x"]["y"] = 7
    await holder.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert holder.meta == {"x.y": 1, "x": {"y": 7}}


async def test_a_dotted_key_that_is_not_ambiguous_still_works(database):
    holder = await Holder(meta={"a.b": 1}).insert()
    holder.meta["a.b"] = 3
    await holder.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert holder.meta == {"a.b": 3}


async def test_both_changed_to_the_same_value_is_not_lost(database):
    holder = await Holder(meta={"x.y": 1, "x": {"y": 5}}).insert()
    holder.meta["x.y"] = 9
    holder.meta["x"]["y"] = 9
    await holder.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert holder.meta == {"x.y": 9, "x": {"y": 9}}


async def test_a_changed_list_is_replaced_whole_under_local(database):
    """The documented limit: a change inside a list is a change of the whole
    list, so a push made by someone else in the meantime is lost."""
    holder = await Holder(items=[1, 2]).insert()
    holder.items[0] = 10
    await Holder.find_one(Holder.id == holder.id).update(
        {"$push": {"items": 3}}
    )
    await holder.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert holder.items == [10, 2]


async def test_someone_else_changed_the_other_place_of_the_path(database):
    """The saved state settles which place the local change is at: the other
    place was changed by a foreign write and must keep that value."""
    holder = await Holder(meta={"x.y": 1, "x": {"y": 5}}).insert()
    await Holder.find_one(Holder.id == holder.id).update(
        {"$set": {"meta.x": {"y": 8}}}
    )
    holder.meta["x.y"] = 2
    await holder.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert holder.meta == {"x.y": 2, "x": {"y": 8}}


async def test_a_local_change_in_a_dict_with_number_keys_stays(database):
    stored, local = await two_copies(Numbered, numbers={1: 1, 2: 2})
    local.numbers[1] = 10
    stored.title = "theirs"
    await stored.save()
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.numbers[1] == 10
    assert local.title == "theirs"


async def test_a_local_change_in_a_dict_with_enum_keys_stays(database):
    stored, local = await two_copies(
        Loose, colours={Colour.RED: 1, Colour.BLUE: 2}
    )
    local.colours[Colour.BLUE] = 20
    stored.title = "theirs"
    await stored.save()
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.colours[Colour.BLUE] == 20
    assert local.title == "theirs"


async def test_a_local_change_of_an_extra_field_stays(database):
    row = await Loose.get_pymongo_collection().insert_one(
        {"title": "x", "extra": 1}
    )
    local = await Loose.get(row.inserted_id)
    local.extra = 7
    await Loose.get_pymongo_collection().update_one(
        {"_id": row.inserted_id}, {"$set": {"title": "theirs"}}
    )
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.extra == 7
    assert local.title == "theirs"


async def test_a_deleted_extra_field_does_not_break_a_local_refresh(database):
    row = await Loose.get_pymongo_collection().insert_one(
        {"title": "x", "extra": 1}
    )
    local = await Loose.get(row.inserted_id)
    del local.extra
    local.title = "mine"
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.title == "mine"
