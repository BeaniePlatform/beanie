"""`merge_models` replaces a nested model whenever the incoming value is an
instance of a different model class (sibling union members or subclass union
members), including with `keep_excluded=True` and `allow_frozen=True`, instead
of mutating the old instance field by field."""

from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field

from beanie import Document
from beanie._odm.utils.parsing import merge_models
from tests.support.database import init

pytestmark = pytest.mark.feature


class CirclePart(BaseModel):
    radius: int


class SquarePart(BaseModel):
    side: int


class RoundBadgePart(BaseModel):
    kind: Literal["round"] = "round"
    size: int


class FlatBadgePart(BaseModel):
    kind: Literal["flat"] = "flat"
    size: int


class BaseNodePart(BaseModel):
    label: str


class DetailedNodePart(BaseNodePart):
    weight: int


class TaggedNodePart(BaseNodePart):
    pass


class FrozenCirclePart(BaseModel):
    model_config = ConfigDict(frozen=True)
    radius: int


class FrozenSquarePart(BaseModel):
    model_config = ConfigDict(frozen=True)
    side: int


class CachedCirclePart(BaseModel):
    radius: int
    local_cache: str = Field(default="empty", exclude=True)


class CachedSquarePart(BaseModel):
    side: int
    local_cache: str = Field(default="empty", exclude=True)


class WrapperPart(BaseModel):
    inner: CirclePart | SquarePart


class Canvas(Document):
    title: str = ""
    shape: CirclePart | SquarePart
    badge: RoundBadgePart | FlatBadgePart = RoundBadgePart(size=1)
    wrapper: WrapperPart | None = None

    class Settings:
        use_state_management = True


async def test_refresh_replaces_union_nested_model_with_different_fields() -> (
    None
):
    async with init(Canvas):
        canvas = await Canvas(
            title="sketch", shape=CirclePart(radius=5)
        ).insert()
        await Canvas.get_pymongo_collection().update_one(
            {"_id": canvas.id},
            {"$set": {"shape": {"side": 10}}},
        )

        await canvas.refresh()

        assert type(canvas.shape) is SquarePart
        assert canvas.shape == SquarePart(side=10)


async def test_refresh_replaces_union_nested_model_with_matching_field_names() -> (
    None
):
    async with init(Canvas):
        canvas = await Canvas(
            title="sketch",
            shape=CirclePart(radius=5),
            badge=RoundBadgePart(size=5),
        ).insert()
        await Canvas.get_pymongo_collection().update_one(
            {"_id": canvas.id},
            {"$set": {"badge": {"kind": "flat", "size": 10}}},
        )

        await canvas.refresh()

        assert type(canvas.badge) is FlatBadgePart
        assert canvas.badge == FlatBadgePart(kind="flat", size=10)


async def test_refresh_replaces_deeply_nested_union_model() -> None:
    async with init(Canvas):
        canvas = await Canvas(
            title="sketch",
            shape=CirclePart(radius=5),
            wrapper=WrapperPart(inner=CirclePart(radius=3)),
        ).insert()
        await Canvas.get_pymongo_collection().update_one(
            {"_id": canvas.id},
            {"$set": {"wrapper.inner": {"side": 7}}},
        )

        await canvas.refresh()

        assert canvas.wrapper is not None
        assert type(canvas.wrapper.inner) is SquarePart
        assert canvas.wrapper.inner == SquarePart(side=7)


async def test_update_replaces_union_nested_model_in_memory() -> None:
    async with init(Canvas):
        canvas = await Canvas(
            title="sketch", shape=CirclePart(radius=5)
        ).insert()

        await canvas.update({"$set": {"shape": {"side": 12}}})

        assert type(canvas.shape) is SquarePart
        assert canvas.shape == SquarePart(side=12)


def test_merge_models_replaces_mismatched_nested_classes_directly() -> None:
    class HolderPart(BaseModel):
        shape: CirclePart | SquarePart
        badge: RoundBadgePart | FlatBadgePart

    left = HolderPart(
        shape=CirclePart(radius=5),
        badge=RoundBadgePart(size=5),
    )
    right = HolderPart(
        shape=SquarePart(side=10),
        badge=FlatBadgePart(size=10),
    )

    merge_models(left, right)

    assert type(left.shape) is SquarePart
    assert left.shape == SquarePart(side=10)
    assert type(left.badge) is FlatBadgePart
    assert left.badge == FlatBadgePart(kind="flat", size=10)


def test_merge_models_replaces_subclass_nested_model_both_directions() -> None:
    class NodeHolderPart(BaseModel):
        node: DetailedNodePart | TaggedNodePart | BaseNodePart

    # Base -> Subclass with extra field (isinstance(right, type(left)) is True!)
    base_to_detailed = NodeHolderPart(node=BaseNodePart(label="root"))
    merge_models(
        base_to_detailed,
        NodeHolderPart(node=DetailedNodePart(label="leaf", weight=42)),
    )
    assert type(base_to_detailed.node) is DetailedNodePart
    assert base_to_detailed.node == DetailedNodePart(label="leaf", weight=42)

    # Base -> Subclass with identical fields (isinstance(right, type(left)) is True!)
    base_to_tagged = NodeHolderPart(node=BaseNodePart(label="root"))
    merge_models(
        base_to_tagged,
        NodeHolderPart(node=TaggedNodePart(label="tagged")),
    )
    assert type(base_to_tagged.node) is TaggedNodePart
    assert base_to_tagged.node == TaggedNodePart(label="tagged")

    # Subclass -> Base
    detailed_to_base = NodeHolderPart(
        node=DetailedNodePart(label="leaf", weight=42)
    )
    merge_models(
        detailed_to_base,
        NodeHolderPart(node=BaseNodePart(label="plain")),
    )
    assert type(detailed_to_base.node) is BaseNodePart
    assert detailed_to_base.node == BaseNodePart(label="plain")


def test_merge_models_replaces_mismatched_nested_classes_with_keep_excluded() -> (
    None
):
    class CachedHolderPart(BaseModel):
        shape: CachedCirclePart | CachedSquarePart | SquarePart

    left = CachedHolderPart(
        shape=CachedCirclePart(radius=5, local_cache="warm")
    )
    merge_models(
        left,
        CachedHolderPart(shape=CachedSquarePart(side=10)),
        keep_excluded=True,
    )
    assert type(left.shape) is CachedSquarePart
    assert left.shape.side == 10
    assert left.shape.local_cache == "warm"

    left_other = CachedHolderPart(
        shape=CachedCirclePart(radius=5, local_cache="warm")
    )
    merge_models(
        left_other,
        CachedHolderPart(shape=SquarePart(side=12)),
        keep_excluded=True,
    )
    assert type(left_other.shape) is SquarePart
    assert left_other.shape == SquarePart(side=12)


def test_merge_models_replaces_mismatched_nested_classes_with_allow_frozen() -> (
    None
):
    class FrozenFieldHolderPart(BaseModel):
        shape: (
            CirclePart | SquarePart | FrozenCirclePart | FrozenSquarePart
        ) = Field(frozen=True)

    left = FrozenFieldHolderPart(shape=CirclePart(radius=5))
    merge_models(
        left,
        FrozenFieldHolderPart(shape=FrozenSquarePart(side=9)),
        allow_frozen=True,
    )
    assert type(left.shape) is FrozenSquarePart
    assert left.shape == FrozenSquarePart(side=9)

    left_frozen = FrozenFieldHolderPart(shape=FrozenCirclePart(radius=4))
    merge_models(
        left_frozen,
        FrozenFieldHolderPart(shape=SquarePart(side=8)),
        allow_frozen=True,
    )
    assert type(left_frozen.shape) is SquarePart
    assert left_frozen.shape == SquarePart(side=8)
