"""`refresh(merge_strategy=MergeStrategy.LOCAL)` with unsaved changes of
plain and nested fields: the fresh stored document is the base, the local
changes stay on top of it. Written as behavior (the document as the user sees
it after the call)."""

import pytest
from pydantic import BaseModel, ConfigDict, Field

from beanie import Document
from beanie.documents import MergeStrategy
from tests.support.database import init

pytestmark = pytest.mark.feature


class Pane(BaseModel):
    label: str


class Gauge(BaseModel):
    level: float


class Frame(BaseModel):
    width: int
    pane: Pane
    spare: Pane | Gauge
    gauge: Gauge | None = None


def make_frame() -> Frame:
    return Frame(width=1, pane=Pane(label="test"), spare=Pane(label="test"))


class Merge(Document):
    title: str = "TEST"
    total: int = 1
    frame: Frame = Field(default_factory=make_frame)
    gauge: Gauge | None = None

    class Settings:
        use_state_management = True


class Panel(BaseModel):
    size: int = 100
    label: str = "test"
    marks: list[int] = [1, 2, 3, 4, 5]


class Sheet(Document):
    width: int
    height: int
    panel: Panel

    class Settings:
        use_state_management = True
        state_management_replace_objects = True


class Seal(BaseModel):
    model_config = ConfigDict(frozen=True)

    across: int = 0
    down: int = 0


class Sealed(Document):
    title: str = "l"
    seal: Seal = Seal()

    class Settings:
        use_state_management = True


class AliasedPart(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    renamed: int = Field(default=0, alias="stored_name")


class Aliased(Document):
    part: AliasedPart = AliasedPart()
    title: str = "al"

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Merge, Sheet, Sealed, Aliased) as database:
        yield database


async def two_copies(model=Merge, **fields):
    stored = await model(**fields).insert()
    return stored, await model.get(stored.id)


async def test_refresh_local_keeps_the_local_changes_on_top(database):
    stored, local = await two_copies()
    await Merge.find_one(Merge.id == stored.id).update({"$set": {"total": 5}})
    local.title = "local"
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert (local.title, local.total) == ("local", 5)


async def test_a_local_change_and_a_remote_change_of_other_fields_both_stay(
    database,
):
    remote, local = await two_copies()
    local.title = "mine"
    remote.total = 100
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.title == "mine"
    assert local.total == 100


async def test_both_sides_changed_the_same_field_the_local_value_wins(
    database,
):
    remote, local = await two_copies()
    local.title = "mine"
    remote.title = "theirs"
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.title == "mine"


async def test_a_local_value_equal_to_the_remote_one_is_just_that_value(
    database,
):
    remote, local = await two_copies()
    local.title = "same"
    remote.title = "same"
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.title == "same"


async def test_the_remote_value_is_kept_for_a_field_changed_only_there(
    database,
):
    remote, local = await two_copies()
    remote.title = "theirs"
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.title == "theirs"


async def test_a_local_change_survives_a_save_after_the_refresh(database):
    remote, local = await two_copies()
    local.title = "mine"
    remote.total = 100
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    await local.save_changes()

    stored = await Merge.get(local.id)
    assert stored.title == "mine"
    assert stored.total == 100


async def test_a_local_value_set_to_none_stays_none(database):
    remote, local = await two_copies(gauge=Gauge(level=1.5))
    local.gauge = None
    remote.total = 100
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.gauge is None
    assert local.total == 100


async def test_changes_of_different_leaves_of_one_nested_model_both_stay(
    database,
):
    remote, local = await two_copies()
    local.frame.width = 5
    remote.frame.pane.label = "theirs"
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.frame.width == 5
    assert local.frame.pane.label == "theirs"


async def test_the_same_nested_leaf_changed_on_both_sides_takes_the_local_value(
    database,
):
    remote, local = await two_copies()
    local.frame.pane.label = "mine"
    remote.frame.pane.label = "theirs"
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.frame.pane.label == "mine"


async def test_a_whole_nested_model_replaced_locally_is_kept(database):
    remote, local = await two_copies()
    local.frame = Frame(
        width=9, pane=Pane(label="mine"), spare=Pane(label="mine")
    )
    remote.title = "theirs"
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.frame.width == 9
    assert local.frame.pane.label == "mine"
    assert local.title == "theirs"


async def test_a_nested_model_changed_locally_stays_when_another_field_changed_remotely(
    database,
):
    stored = await Sheet(width=1, height=2, panel=Panel()).insert()
    local = await Sheet.get(stored.id)
    local.panel.size = 321
    stored.height = 22
    await stored.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    await local.save_changes()

    assert local.height == 22
    fresh = await Sheet.get(stored.id)
    assert fresh.panel.size == 321
    assert fresh.height == 22


async def test_a_frozen_nested_model_is_replaced_by_the_stored_one(database):
    stored, local = await two_copies(Sealed, seal=Seal(across=1))
    held = local.seal
    stored.seal = Seal(across=2)
    await stored.save()
    await local.refresh()
    assert local.seal.across == 2
    assert local.seal is not held


async def test_a_frozen_nested_model_replaced_locally_is_kept_whole(database):
    stored, local = await two_copies(Sealed, seal=Seal(across=1, down=1))
    local.seal = Seal(across=5, down=6)
    stored.seal = Seal(across=1, down=9)
    stored.title = "theirs"
    await stored.save()
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    # the stored leaves of the frozen model are dropped, also `down` that the
    # other side changed
    assert local.seal == Seal(across=5, down=6)
    assert local.title == "theirs"
    assert local.beanie_state.is_changed is True
    await local.save_changes()
    assert (await Sealed.get(local.id)).seal == Seal(across=5, down=6)


async def test_a_local_change_inside_a_nested_model_with_an_alias_stays(
    database,
):
    stored, local = await two_copies(Aliased)
    local.part.renamed = 7
    stored.title = "theirs"
    await stored.save()
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.part.renamed == 7
    assert local.title == "theirs"
    assert local.beanie_state.is_changed is True
