"""Every query operator validates the Python types and shapes of its operands
up front and raises `QueryError` with a hint, without hardcoding
MongoDB-version-dependent enums such as BSON type lists or regex flag letters
(BEANI-2362, 1074 A)."""

import re

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.operators import (
    BitsAllClear,
    BitsAllSet,
    BitsAnyClear,
    BitsAnySet,
    Box,
    ElemMatch,
    Exists,
    Expr,
    GeoIntersects,
    GeoWithin,
    JsonSchema,
    Mod,
    Near,
    NearSphere,
    RegEx,
    Size,
    Text,
    Type,
)
from tests.support.database import init

pytestmark = pytest.mark.contract


class CatalogItem(Document):
    name: str
    price: int = 0
    flags: int = 0
    tags: list[str] = []
    where: dict = {}


@pytest.fixture
async def database():
    async with init(CatalogItem) as database:
        yield database


INVALID_CALLS = [
    pytest.param(
        lambda: Size(CatalogItem.tags, -1),
        r"Size.*-1",
        "Size(",
        id="Size-negative",
    ),
    pytest.param(
        lambda: Size(CatalogItem.tags, 1.5),
        r"Size.*float",
        "Size(",
        id="Size-float",
    ),
    pytest.param(
        lambda: Size(CatalogItem.tags, "3"),
        r"Size.*str",
        "Size(",
        id="Size-str",
    ),
    pytest.param(
        lambda: Size(CatalogItem.tags, True),
        r"Size.*bool",
        "Size(",
        id="Size-bool",
    ),
    pytest.param(
        lambda: Size(CatalogItem.tags, None),
        r"Size.*NoneType",
        "Size(",
        id="Size-none",
    ),
    pytest.param(
        lambda: ElemMatch(CatalogItem.tags, "bad"),
        r"ElemMatch.*str",
        "ElemMatch(",
        id="ElemMatch-str",
    ),
    pytest.param(
        lambda: ElemMatch(CatalogItem.tags, 123),
        r"ElemMatch.*int",
        "ElemMatch(",
        id="ElemMatch-int",
    ),
    pytest.param(
        lambda: ElemMatch(CatalogItem.tags, [1, 2]),
        r"ElemMatch.*list",
        "ElemMatch(",
        id="ElemMatch-list",
    ),
    pytest.param(
        lambda: BitsAllClear(123, 5),
        r"BitsAllClear.*int",
        "model field",
        id="BitsAllClear-bad-field",
    ),
    pytest.param(
        lambda: BitsAllClear(CatalogItem.flags, "smth"),
        r"BitsAllClear.*str",
        "bitmask",
        id="BitsAllClear-str-mask",
    ),
    pytest.param(
        lambda: BitsAllSet(CatalogItem.flags, True),
        r"BitsAllSet.*bool",
        "bitmask",
        id="BitsAllSet-bool-mask",
    ),
    pytest.param(
        lambda: BitsAnyClear(CatalogItem.flags, -1),
        r"BitsAnyClear.*-1",
        "bitmask",
        id="BitsAnyClear-neg-mask",
    ),
    pytest.param(
        lambda: BitsAnySet(CatalogItem.flags, 1.5),
        r"BitsAnySet.*float",
        "bitmask",
        id="BitsAnySet-float-mask",
    ),
    pytest.param(
        lambda: BitsAllClear(CatalogItem.flags, None),
        r"BitsAllClear.*NoneType",
        "bitmask",
        id="BitsAllClear-none-mask",
    ),
    pytest.param(
        lambda: BitsAllSet(CatalogItem.flags, []),
        r"BitsAllSet.*empty",
        "bitmask",
        id="BitsAllSet-empty-list",
    ),
    pytest.param(
        lambda: BitsAnyClear(CatalogItem.flags, ["a"]),
        r"BitsAnyClear.*str",
        "bitmask",
        id="BitsAnyClear-str-in-list",
    ),
    pytest.param(
        lambda: BitsAnySet(CatalogItem.flags, [True]),
        r"BitsAnySet.*bool",
        "bitmask",
        id="BitsAnySet-bool-in-list",
    ),
    pytest.param(
        lambda: BitsAllClear(CatalogItem.flags, [-1]),
        r"BitsAllClear.*-1",
        "bitmask",
        id="BitsAllClear-neg-in-list",
    ),
    pytest.param(
        lambda: Exists(CatalogItem.price, 1),
        r"Exists.*int",
        "True",
        id="Exists-int",
    ),
    pytest.param(
        lambda: Exists(CatalogItem.price, "true"),
        r"Exists.*str",
        "True",
        id="Exists-str",
    ),
    pytest.param(
        lambda: Exists(CatalogItem.price, None),
        r"Exists.*NoneType",
        "True",
        id="Exists-none",
    ),
    pytest.param(
        lambda: Type(123, "string"),
        r"Type.*int",
        "model field",
        id="Type-bad-field",
    ),
    pytest.param(
        lambda: Type(CatalogItem.price, True),
        r"Type.*bool",
        "BSON",
        id="Type-bool",
    ),
    pytest.param(
        lambda: Type(CatalogItem.price, 1.5),
        r"Type.*float",
        "BSON",
        id="Type-float",
    ),
    pytest.param(
        lambda: Type(CatalogItem.price, None),
        r"Type.*NoneType",
        "BSON",
        id="Type-none",
    ),
    pytest.param(
        lambda: Type(CatalogItem.price, ""),
        r"Type.*empty",
        "BSON",
        id="Type-empty-str",
    ),
    pytest.param(
        lambda: Type(CatalogItem.price, []),
        r"Type.*empty",
        "BSON",
        id="Type-empty-list",
    ),
    pytest.param(
        lambda: Type(CatalogItem.price, ["string", True]),
        r"Type.*bool",
        "BSON",
        id="Type-bool-in-list",
    ),
    pytest.param(
        lambda: Type(CatalogItem.price, ["string", ""]),
        r"Type.*empty",
        "BSON",
        id="Type-empty-str-in-list",
    ),
    pytest.param(
        lambda: Type(CatalogItem.price, {"a": 1}),
        r"Type.*dict",
        "BSON",
        id="Type-dict",
    ),
    pytest.param(
        lambda: Expr("not a dict"),
        r"Expr.*str",
        "dict",
        id="Expr-str",
    ),
    pytest.param(
        lambda: Expr(123),
        r"Expr.*int",
        "dict",
        id="Expr-int",
    ),
    pytest.param(
        lambda: Expr(None),
        r"Expr.*NoneType",
        "dict",
        id="Expr-none",
    ),
    pytest.param(
        lambda: Expr([1]),
        r"Expr.*list",
        "dict",
        id="Expr-list",
    ),
    pytest.param(
        lambda: JsonSchema("not a dict"),
        r"JsonSchema.*str",
        "dict",
        id="JsonSchema-str",
    ),
    pytest.param(
        lambda: JsonSchema(123),
        r"JsonSchema.*int",
        "dict",
        id="JsonSchema-int",
    ),
    pytest.param(
        lambda: JsonSchema(None),
        r"JsonSchema.*NoneType",
        "dict",
        id="JsonSchema-none",
    ),
    pytest.param(
        lambda: JsonSchema([1]),
        r"JsonSchema.*list",
        "dict",
        id="JsonSchema-list",
    ),
    pytest.param(
        lambda: Mod(123, 5, 1),
        r"Mod.*int",
        "model field",
        id="Mod-bad-field",
    ),
    pytest.param(
        lambda: Mod(CatalogItem.price, 0, 1),
        r"Mod.*divisor.*0",
        "non-zero",
        id="Mod-zero-divisor",
    ),
    pytest.param(
        lambda: Mod(CatalogItem.price, 1.5, 0),
        r"Mod.*divisor.*float",
        "Mod(",
        id="Mod-float-divisor",
    ),
    pytest.param(
        lambda: Mod(CatalogItem.price, "5", 1),
        r"Mod.*divisor.*str",
        "Mod(",
        id="Mod-str-divisor",
    ),
    pytest.param(
        lambda: Mod(CatalogItem.price, True, 0),
        r"Mod.*divisor.*bool",
        "Mod(",
        id="Mod-bool-divisor",
    ),
    pytest.param(
        lambda: Mod(CatalogItem.price, 5, 1.5),
        r"Mod.*remainder.*float",
        "Mod(",
        id="Mod-float-remainder",
    ),
    pytest.param(
        lambda: Mod(CatalogItem.price, 5, "1"),
        r"Mod.*remainder.*str",
        "Mod(",
        id="Mod-str-remainder",
    ),
    pytest.param(
        lambda: Mod(CatalogItem.price, 5, False),
        r"Mod.*remainder.*bool",
        "Mod(",
        id="Mod-bool-remainder",
    ),
    pytest.param(
        lambda: RegEx(CatalogItem.name, 123),
        r"RegEx.*pattern.*int",
        "RegEx(",
        id="RegEx-int-pattern",
    ),
    pytest.param(
        lambda: RegEx(CatalogItem.name, None),
        r"RegEx.*pattern.*NoneType",
        "RegEx(",
        id="RegEx-none-pattern",
    ),
    pytest.param(
        lambda: RegEx(CatalogItem.name, "^a", 123),
        r"RegEx.*options.*int",
        "options",
        id="RegEx-int-options",
    ),
    pytest.param(
        lambda: RegEx(CatalogItem.name, "^a", True),
        r"RegEx.*options.*bool",
        "options",
        id="RegEx-bool-options",
    ),
    pytest.param(
        lambda: Text(123),
        r"Text.*search.*int",
        "Text(",
        id="Text-int-search",
    ),
    pytest.param(
        lambda: Text(None),
        r"Text.*search.*NoneType",
        "Text(",
        id="Text-none-search",
    ),
    pytest.param(
        lambda: Text("hi", language=123),
        r"Text.*language.*int",
        "language",
        id="Text-int-language",
    ),
    pytest.param(
        lambda: Text("hi", case_sensitive="yes"),
        r"Text.*case_sensitive.*str",
        "case_sensitive",
        id="Text-str-case-sensitive",
    ),
    pytest.param(
        lambda: Text("hi", case_sensitive=1),
        r"Text.*case_sensitive.*int",
        "case_sensitive",
        id="Text-int-case-sensitive",
    ),
    pytest.param(
        lambda: Text("hi", diacritic_sensitive=1),
        r"Text.*diacritic_sensitive.*int",
        "diacritic_sensitive",
        id="Text-int-diacritic-sensitive",
    ),
    pytest.param(
        lambda: GeoIntersects(123, "Point", [1, 2]),
        r"GeoIntersects.*int",
        "model field",
        id="GeoIntersects-bad-field",
    ),
    pytest.param(
        lambda: GeoIntersects(CatalogItem.where, 123, [1, 2]),
        r"GeoIntersects.*geo_type.*int",
        "geo_type",
        id="GeoIntersects-int-type",
    ),
    pytest.param(
        lambda: GeoIntersects(CatalogItem.where, "", [1, 2]),
        r"GeoIntersects.*geo_type.*empty",
        "geo_type",
        id="GeoIntersects-empty-type",
    ),
    pytest.param(
        lambda: GeoIntersects(CatalogItem.where, "Point", "bad"),
        r"GeoIntersects.*coordinates.*str",
        "coordinates",
        id="GeoIntersects-str-coords",
    ),
    pytest.param(
        lambda: GeoWithin(123, "Polygon", [[[0, 0]]]),
        r"GeoWithin.*int",
        "model field",
        id="GeoWithin-bad-field",
    ),
    pytest.param(
        lambda: GeoWithin(CatalogItem.where, 123, [[[0, 0]]]),
        r"GeoWithin.*geo_type.*int",
        "geo_type",
        id="GeoWithin-int-type",
    ),
    pytest.param(
        lambda: GeoWithin(CatalogItem.where, "", [[[0, 0]]]),
        r"GeoWithin.*geo_type.*empty",
        "geo_type",
        id="GeoWithin-empty-type",
    ),
    pytest.param(
        lambda: GeoWithin(CatalogItem.where, "Polygon", "bad"),
        r"GeoWithin.*coordinates.*str",
        "coordinates",
        id="GeoWithin-str-coords",
    ),
    pytest.param(
        lambda: Box(123, [0, 0], [1, 1]),
        r"Box.*int",
        "model field",
        id="Box-bad-field",
    ),
    pytest.param(
        lambda: Box(CatalogItem.where, "bad", [1, 1]),
        r"Box.*lower_left.*str",
        "[longitude, latitude]",
        id="Box-str-corner",
    ),
    pytest.param(
        lambda: Box(CatalogItem.where, [0], [1, 1]),
        r"Box.*lower_left",
        "[longitude, latitude]",
        id="Box-short-corner",
    ),
    pytest.param(
        lambda: Box(CatalogItem.where, [0, "x"], [1, 1]),
        r"Box.*lower_left.*str",
        "[longitude, latitude]",
        id="Box-str-coord",
    ),
    pytest.param(
        lambda: Box(CatalogItem.where, [True, 0], [1, 1]),
        r"Box.*lower_left.*bool",
        "[longitude, latitude]",
        id="Box-bool-coord",
    ),
    pytest.param(
        lambda: Box(CatalogItem.where, [0, 0], [1, 2, 3]),
        r"Box.*upper_right",
        "[longitude, latitude]",
        id="Box-long-corner",
    ),
    pytest.param(
        lambda: Near(123, 1.0, 2.0),
        r"Near.*int",
        "model field",
        id="Near-bad-field",
    ),
    pytest.param(
        lambda: Near(CatalogItem.where, "1", 2.0),
        r"Near.*longitude.*str",
        "longitude",
        id="Near-str-longitude",
    ),
    pytest.param(
        lambda: Near(CatalogItem.where, True, 2.0),
        r"Near.*longitude.*bool",
        "longitude",
        id="Near-bool-longitude",
    ),
    pytest.param(
        lambda: Near(CatalogItem.where, 1.0, "2"),
        r"Near.*latitude.*str",
        "latitude",
        id="Near-str-latitude",
    ),
    pytest.param(
        lambda: Near(CatalogItem.where, 1.0, True),
        r"Near.*latitude.*bool",
        "latitude",
        id="Near-bool-latitude",
    ),
    pytest.param(
        lambda: Near(CatalogItem.where, 1.0, 2.0, max_distance="5"),
        r"Near.*max_distance.*str",
        "max_distance",
        id="Near-str-max-distance",
    ),
    pytest.param(
        lambda: Near(CatalogItem.where, 1.0, 2.0, max_distance=True),
        r"Near.*max_distance.*bool",
        "max_distance",
        id="Near-bool-max-distance",
    ),
    pytest.param(
        lambda: Near(CatalogItem.where, 1.0, 2.0, max_distance=-1),
        r"Near.*max_distance.*-1",
        "max_distance",
        id="Near-neg-max-distance",
    ),
    pytest.param(
        lambda: NearSphere(CatalogItem.where, 1.0, 2.0, min_distance=True),
        r"NearSphere.*min_distance.*bool",
        "min_distance",
        id="NearSphere-bool-min-distance",
    ),
    pytest.param(
        lambda: NearSphere(CatalogItem.where, 1.0, 2.0, min_distance=-1),
        r"NearSphere.*min_distance.*-1",
        "min_distance",
        id="NearSphere-neg-min-distance",
    ),
]


@pytest.mark.parametrize("build, msg_match, hint_fragment", INVALID_CALLS)
def test_operator_rejects_invalid_operand_with_query_error_and_hint(
    database, build, msg_match, hint_fragment
):
    with pytest.raises(QueryError, match=msg_match) as caught:
        build()

    assert hint_fragment in (caught.value.beanie_hint or "")


def test_operators_do_not_hardcode_mongodb_version_dependent_enums(database):
    """Forward compatibility (1074 A): unknown BSON type names/numbers, regex
    flag letters, and GeoJSON shape names pass through as long as their Python
    type and shape are valid."""
    assert Type(CatalogItem.price, "futureBsonType").query == {
        "price": {"$type": "futureBsonType"}
    }
    assert Type(CatalogItem.price, 999).query == {"price": {"$type": 999}}
    assert Type(CatalogItem.price, ["string", "futureType", 999]).query == {
        "price": {"$type": ["string", "futureType", 999]}
    }
    assert RegEx(CatalogItem.name, "^a", "z").query == {
        "name": {"$regex": "^a", "$options": "z"}
    }
    compiled = re.compile(r"^a")
    assert RegEx(CatalogItem.name, compiled).query == {
        "name": {"$regex": compiled}
    }
    assert GeoIntersects(CatalogItem.where, "FutureShape", [1, 2]).query == {
        "where": {
            "$geoIntersects": {
                "$geometry": {"type": "FutureShape", "coordinates": [1, 2]}
            }
        }
    }
    assert BitsAllClear(CatalogItem.flags, 5).query == {
        "flags": {"$bitsAllClear": 5}
    }
    assert BitsAllSet(CatalogItem.flags, b"\x05").query == {
        "flags": {"$bitsAllSet": b"\x05"}
    }
    assert BitsAnyClear(CatalogItem.flags, [0, 2]).query == {
        "flags": {"$bitsAnyClear": [0, 2]}
    }
    assert BitsAnySet(CatalogItem.flags, (1, 3)).query == {
        "flags": {"$bitsAnySet": (1, 3)}
    }
    assert Size(CatalogItem.tags, 0).query == {"tags": {"$size": 0}}
