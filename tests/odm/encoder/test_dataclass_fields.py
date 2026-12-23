"""A dataclass (the standard one or pydantic's) is a type pydantic accepts in
a field, so a Document holding one is written as pydantic dumps it
(`model_dump(mode="python")`: a dict of the fields) and read back equal: as a
field of a Document, as a field of a model inside a Document, and as the items
of a set or a frozenset."""

import dataclasses
import datetime
import decimal
import uuid
from collections.abc import AsyncIterator
from typing import Any

import bson
import pytest
from pydantic import BaseModel, Field, field_serializer
from pydantic.dataclasses import dataclass as pydantic_dataclass

from beanie import Document
from tests.support.database import init
from tests.support.encoded import same

pytestmark = pytest.mark.feature


@dataclasses.dataclass(frozen=True)
class Point:
    x: int
    y: int


@pydantic_dataclass(frozen=True)
class Spot:
    x: int
    y: int


@dataclasses.dataclass(frozen=True)
class Tag:
    label: str


@dataclasses.dataclass(frozen=True)
class Segment:
    start: Point
    end: Point


class Pin(BaseModel):
    point: Point


class Landmark(Document):
    name: str
    point: Point


class SpotLandmark(Document):
    name: str
    spot: Spot


class CheckedLandmark(Document):
    name: str
    point: Point

    class Settings:
        validate_on_save = True


class PinnedLandmark(Document):
    name: str
    pin: Pin


class Route(Document):
    points: set[Point]


class SpotRoute(Document):
    spots: frozenset[Spot]


@pydantic_dataclass
class PydanticBase:
    base_value: int


@dataclasses.dataclass
class StandardChild(PydanticBase):
    child_value: int = 5


@dataclasses.dataclass
class StandardBase:
    base_value: int


@pydantic_dataclass
class PydanticChild(StandardBase):
    child_value: int = 5


class StandardChildLandmark(Document):
    child: StandardChild


class PydanticChildLandmark(Document):
    child: PydanticChild


@pydantic_dataclass(frozen=True)
class Hidden:
    visible: int
    secret: int = Field(default=0, exclude=True)
    aliased_secret: int = Field(default=0, alias="aliasedSecret", exclude=True)


class HiddenLandmark(Document):
    hidden: Hidden


@pydantic_dataclass(frozen=True)
class Alias:
    full_name: str = Field(alias="fullName")


class AliasPart(BaseModel):
    full_name: str = Field(alias="fullName")


class AliasLandmark(Document):
    alias: Alias


class AliasPartLandmark(Document):
    alias: AliasPart


@pydantic_dataclass(frozen=True)
class Loud:
    label: str

    @field_serializer("label")
    def shout(self, value: str) -> str:
        return value.upper()


class LoudPart(BaseModel):
    label: str

    @field_serializer("label")
    def shout(self, value: str) -> str:
        return value.upper()


class LoudLandmark(Document):
    loud: Loud


class LoudPartLandmark(Document):
    loud: LoudPart


@pydantic_dataclass(frozen=True)
class Price:
    amount: decimal.Decimal
    at: datetime.datetime
    code: uuid.UUID


class PricePart(BaseModel):
    amount: decimal.Decimal
    at: datetime.datetime
    code: uuid.UUID


class PriceLandmark(Document):
    price: Price


class PricePartLandmark(Document):
    price: PricePart


class Shelf(Document):
    tags: set[Tag]


class PointList(Document):
    points: list[Point]


class PointMap(Document):
    points: dict[str, Point]


class MaybePoint(Document):
    point: Point | None = None


class DefaultFactoryPoint(Document):
    point: Point = Field(default_factory=lambda: Point(7, 8))


class Path(Document):
    segment: Segment


class Marker(Document):
    name: str
    point: Point


@pytest.fixture
async def database() -> AsyncIterator[None]:
    async with init(
        Landmark,
        SpotLandmark,
        CheckedLandmark,
        PinnedLandmark,
        Route,
        SpotRoute,
        Shelf,
        PointList,
        PointMap,
        MaybePoint,
        DefaultFactoryPoint,
        Path,
        Marker,
        StandardChildLandmark,
        PydanticChildLandmark,
        HiddenLandmark,
        AliasLandmark,
        AliasPartLandmark,
        LoudLandmark,
        LoudPartLandmark,
        PriceLandmark,
        PricePartLandmark,
    ):
        yield


async def stored(model: type[Document], document_id: Any) -> dict[str, Any]:
    row = await model.beanie_model.pymongo_collection().find_one(
        {"_id": document_id}
    )
    assert row is not None
    row.pop("_id")
    return row


def dumped(document: Document) -> dict[str, Any]:
    return document.model_dump(mode="python", exclude={"id"})


async def test_a_standard_dataclass_field_is_written_and_read_back_equal(
    database,
):
    saved = await Landmark(name="gate", point=Point(1, 2)).insert()
    found = await Landmark.get(saved.id)
    assert found == saved
    assert found.point == Point(1, 2)
    assert type(found.point) is Point


async def test_a_pydantic_dataclass_field_is_written_and_read_back_equal(
    database,
):
    saved = await SpotLandmark(name="gate", spot=Spot(1, 2)).insert()
    found = await SpotLandmark.get(saved.id)
    assert found == saved
    assert found.spot == Spot(1, 2)
    assert type(found.spot) is Spot


async def test_a_dataclass_field_is_stored_as_pydantic_dumps_it(database):
    saved = await Landmark(name="gate", point=Point(1, 2)).insert()
    assert await stored(Landmark, saved.id) == dumped(saved)
    assert (await stored(Landmark, saved.id))["point"] == {"x": 1, "y": 2}


async def test_a_pydantic_dataclass_field_is_stored_as_pydantic_dumps_it(
    database,
):
    saved = await SpotLandmark(name="gate", spot=Spot(1, 2)).insert()
    assert await stored(SpotLandmark, saved.id) == dumped(saved)
    assert (await stored(SpotLandmark, saved.id))["spot"] == {"x": 1, "y": 2}


async def test_a_dataclass_field_is_written_with_validate_on_save(database):
    saved = await CheckedLandmark(name="gate", point=Point(1, 2)).insert()
    assert await CheckedLandmark.get(saved.id) == saved
    assert await stored(CheckedLandmark, saved.id) == dumped(saved)


async def test_a_dataclass_field_is_saved_again_after_a_change(database):
    saved = await Landmark(name="gate", point=Point(1, 2)).insert()
    saved.point = Point(3, 4)
    await saved.save()
    assert (await Landmark.get(saved.id)).point == Point(3, 4)
    assert (await stored(Landmark, saved.id))["point"] == {"x": 3, "y": 4}


async def test_a_model_holding_a_dataclass_is_written_and_read_back_equal(
    database,
):
    saved = await PinnedLandmark(
        name="gate", pin=Pin(point=Point(1, 2))
    ).insert()
    found = await PinnedLandmark.get(saved.id)
    assert found == saved
    assert await stored(PinnedLandmark, saved.id) == dumped(saved)


async def test_a_set_of_frozen_dataclasses_is_written_and_read_back_equal(
    database,
):
    saved = await Route(points={Point(1, 2), Point(3, 4)}).insert()
    found = await Route.get(saved.id)
    assert found == saved
    assert found.points == {Point(1, 2), Point(3, 4)}
    row = await stored(Route, saved.id)
    assert row["points"] == [
        {"x": 1, "y": 2},
        {"x": 3, "y": 4},
    ]


async def test_a_frozenset_of_pydantic_dataclasses_is_written_and_read_back(
    database,
):
    saved = await SpotRoute(spots=frozenset({Spot(1, 2), Spot(3, 4)})).insert()
    found = await SpotRoute.get(saved.id)
    assert found == saved
    assert found.spots == frozenset({Spot(1, 2), Spot(3, 4)})
    row = await stored(SpotRoute, saved.id)
    assert row["spots"] == [
        {"x": 1, "y": 2},
        {"x": 3, "y": 4},
    ]


async def test_a_set_of_dataclasses_is_stored_as_a_sorted_list(
    database,
):
    saved = await Shelf(tags={Tag(c) for c in "qwertyu"}).insert()
    row = await stored(Shelf, saved.id)
    assert row["tags"] == [{"label": c} for c in sorted("qwertyu")]
    assert (await Shelf.get(saved.id)).tags == saved.tags


async def test_a_list_of_dataclasses_is_stored_as_a_list_of_documents(
    database,
):
    saved = await PointList(points=[Point(3, 4), Point(1, 2)]).insert()
    assert await stored(PointList, saved.id) == dumped(saved)
    assert (await stored(PointList, saved.id))["points"] == [
        {"x": 3, "y": 4},
        {"x": 1, "y": 2},
    ]
    assert await PointList.get(saved.id) == saved


async def test_a_dict_of_dataclasses_is_stored_as_a_document_of_documents(
    database,
):
    saved = await PointMap(points={"gate": Point(1, 2)}).insert()
    assert await stored(PointMap, saved.id) == dumped(saved)
    found = await PointMap.get(saved.id)
    assert found == saved
    assert type(found.points["gate"]) is Point


async def test_an_optional_dataclass_with_a_value_is_stored_as_a_document(
    database,
):
    saved = await MaybePoint(point=Point(1, 2)).insert()
    assert await stored(MaybePoint, saved.id) == dumped(saved)
    found = await MaybePoint.get(saved.id)
    assert found == saved
    assert type(found.point) is Point


async def test_an_optional_dataclass_set_to_none_is_stored_as_null(database):
    saved = await MaybePoint().insert()
    assert (await stored(MaybePoint, saved.id))["point"] is None
    assert (await MaybePoint.get(saved.id)).point is None


async def test_a_default_factory_dataclass_is_stored_and_read_back(database):
    saved = await DefaultFactoryPoint().insert()
    assert (await stored(DefaultFactoryPoint, saved.id))["point"] == {
        "x": 7,
        "y": 8,
    }
    found = await DefaultFactoryPoint.get(saved.id)
    assert found.point == Point(7, 8)
    assert type(found.point) is Point


async def test_a_dataclass_inside_a_dataclass_is_stored_as_nested_documents(
    database,
):
    saved = await Path(segment=Segment(Point(1, 2), Point(3, 4))).insert()
    assert (await stored(Path, saved.id))["segment"] == {
        "start": {"x": 1, "y": 2},
        "end": {"x": 3, "y": 4},
    }
    found = await Path.get(saved.id)
    assert found == saved
    assert type(found.segment.start) is Point


async def seed(name: str, point: dict[str, int]) -> Any:
    """A row written by pymongo, not by Beanie."""
    result = await Marker.beanie_model.pymongo_collection().insert_one(
        {"name": name, "point": point}
    )
    return result.inserted_id


async def test_a_dataclass_is_stored_by_its_aliases_like_a_model_part(
    database,
):
    saved = await AliasLandmark(alias=Alias(fullName="Ada")).insert()
    part = await AliasPartLandmark(alias=AliasPart(fullName="Ada")).insert()
    assert (await stored(AliasLandmark, saved.id))["alias"] == {
        "fullName": "Ada"
    }
    assert same(
        await stored(AliasLandmark, saved.id),
        await stored(AliasPartLandmark, part.id),
    )
    assert await AliasLandmark.get(saved.id) == saved


async def test_a_field_serializer_of_a_dataclass_is_not_called_like_a_model_part(
    database,
):
    saved = await LoudLandmark(loud=Loud("quiet")).insert()
    part = await LoudPartLandmark(loud=LoudPart(label="quiet")).insert()
    assert (await stored(LoudLandmark, saved.id))["loud"] == {"label": "quiet"}
    assert same(
        await stored(LoudLandmark, saved.id),
        await stored(LoudPartLandmark, part.id),
    )
    assert await LoudLandmark.get(saved.id) == saved


async def test_a_dataclass_stores_its_leaves_by_the_scalar_table_like_a_model_part(
    database,
):
    amount = decimal.Decimal("12.50")
    at = datetime.datetime(2026, 1, 2, 3, 4, 5, 678000)
    code = uuid.UUID("12345678-1234-5678-1234-567812345678")
    saved = await PriceLandmark(
        price=Price(amount=amount, at=at, code=code)
    ).insert()
    part = await PricePartLandmark(
        price=PricePart(amount=amount, at=at, code=code)
    ).insert()
    row = await stored(PriceLandmark, saved.id)
    assert isinstance(row["price"]["amount"], bson.Decimal128)
    assert isinstance(row["price"]["code"], bson.Binary)
    assert same(row, await stored(PricePartLandmark, part.id))
    assert await PriceLandmark.get(saved.id) == saved


async def test_find_one_by_a_dataclass_expression_finds_the_row(database):
    await seed("a", {"x": 1, "y": 2})
    await Marker(name="b", point=Point(3, 4)).insert()
    found = await Marker.find_one(Marker.point == Point(3, 4))
    assert found is not None
    assert found.name == "b"
    found = await Marker.find_one(Marker.point == Point(1, 2))
    assert found is not None
    assert found.name == "a"


async def test_find_one_by_a_raw_filter_with_a_dataclass_finds_the_row(
    database,
):
    await seed("a", {"x": 1, "y": 2})
    await Marker(name="b", point=Point(3, 4)).insert()
    found = await Marker.find_one({"point": Point(1, 2)})
    assert found is not None
    assert found.name == "a"


async def test_an_update_with_a_dataclass_value_stores_a_document(database):
    row_id = await seed("a", {"x": 1, "y": 2})
    await Marker.find_one(Marker.id == row_id).update(
        {"$set": {"point": Point(5, 6)}}
    )
    assert (await stored(Marker, row_id))["point"] == {"x": 5, "y": 6}


async def test_set_with_a_dataclass_value_stores_a_document(database):
    row_id = await seed("a", {"x": 1, "y": 2})
    found = await Marker.get(row_id)
    await found.set({Marker.point: Point(5, 6)})
    assert (await stored(Marker, row_id))["point"] == {"x": 5, "y": 6}
    assert found.point == Point(5, 6)


async def test_a_standard_subclass_of_a_pydantic_dataclass_keeps_its_own_fields(
    database,
):
    saved = await StandardChildLandmark(
        child=StandardChild(base_value=1, child_value=2)
    ).insert()
    assert (await stored(StandardChildLandmark, saved.id))["child"] == {
        "base_value": 1,
        "child_value": 2,
    }
    assert await StandardChildLandmark.get(saved.id) == saved


async def test_a_pydantic_subclass_of_a_standard_dataclass_keeps_its_own_fields(
    database,
):
    saved = await PydanticChildLandmark(
        child=PydanticChild(base_value=1, child_value=2)
    ).insert()
    assert (await stored(PydanticChildLandmark, saved.id))["child"] == {
        "base_value": 1,
        "child_value": 2,
    }
    assert await PydanticChildLandmark.get(saved.id) == saved


async def test_an_excluded_field_of_a_dataclass_is_not_stored(database):
    saved = await HiddenLandmark(
        hidden=Hidden(visible=1, secret=2, aliasedSecret=3)
    ).insert()
    assert (await stored(HiddenLandmark, saved.id))["hidden"] == {"visible": 1}
    found = await HiddenLandmark.get(saved.id)
    assert found.hidden == Hidden(visible=1, secret=0, aliasedSecret=0)


async def test_a_query_path_into_a_dataclass_field_reaches_its_field(database):
    await seed("a", {"x": 1, "y": 2})
    await Marker(name="b", point=Point(3, 4)).insert()
    found = await Marker.find_one(Marker.point.x == 3)
    assert found is not None
    assert found.name == "b"
    found = await Marker.find_one(Marker.point.y == 2)
    assert found is not None
    assert found.name == "a"


async def test_a_query_path_into_nested_dataclasses_reaches_the_inner_field(
    database,
):
    await Path(segment=Segment(Point(1, 2), Point(3, 4))).insert()
    found = await Path.find_one(Path.segment.end.x == 3)
    assert found is not None
    assert found.segment.start == Point(1, 2)


async def test_a_query_path_into_a_dataclass_uses_the_alias_of_its_field(
    database,
):
    saved = await AliasLandmark(alias=Alias(fullName="Ada")).insert()
    found = await AliasLandmark.find_one(
        AliasLandmark.alias.full_name == "Ada"
    )
    assert found is not None
    assert found.id == saved.id
