"""The calls of the operator docstrings give the queries printed there: the
operators take the name of a field as text, and no model is needed."""

import pytest

from beanie.operators import (
    All,
    BitsAllClear,
    BitsAllSet,
    BitsAnyClear,
    BitsAnySet,
    Exists,
    Expr,
    GeoIntersects,
    GeoWithin,
    GeoWithinTypes,
    JsonSchema,
    Mod,
    Near,
    NearSphere,
    RegEx,
    Size,
    Text,
    Type,
)

pytestmark = pytest.mark.unit

TRIANGLE = [[[10, 10], [10, 14], [14, 10], [10, 10]]]
BOX = [[[2, 2], [2, 9], [8, 9], [8, 2], [2, 2]]]


def test_expr():
    q = Expr({"$gt": ["$ordered", "$shipped"]})
    assert q == {"$expr": {"$gt": ["$ordered", "$shipped"]}}


def test_json_schema():
    q = JsonSchema({"required": ["email"]})
    assert q == {"$jsonSchema": {"required": ["email"]}}


def test_mod():
    assert Mod("number", 5, 1) == {"number": {"$mod": [5, 1]}}


def test_regex():
    q = RegEx("name", "^mc", "i")
    assert q == {"name": {"$regex": "^mc", "$options": "i"}}


def test_regex_without_options_has_no_options_key():
    assert RegEx("name", "^mc") == {"name": {"$regex": "^mc"}}


def test_text():
    q = Text("sourdough starter", case_sensitive=True)
    assert q == {
        "$text": {
            "$search": "sourdough starter",
            "$caseSensitive": True,
            "$diacriticSensitive": False,
        }
    }


def test_text_without_diacritic_option():
    q = Text("coffee", diacritic_sensitive=None)
    assert q == {"$text": {"$search": "coffee", "$caseSensitive": False}}


def test_exists_and_type():
    assert Exists("reading", False) == {"reading": {"$exists": False}}
    assert Exists("reading") == {"reading": {"$exists": True}}
    assert Type("reading", "double") == {"reading": {"$type": "double"}}


def test_bitwise():
    field = "permissions"
    assert BitsAllClear(field, 5) == {"permissions": {"$bitsAllClear": 5}}
    assert BitsAllSet(field, 6) == {"permissions": {"$bitsAllSet": 6}}
    assert BitsAnyClear(field, 9) == {"permissions": {"$bitsAnyClear": 9}}
    assert BitsAnySet(field, 12) == {"permissions": {"$bitsAnySet": 12}}


def test_array():
    assert All("tags", ["python", "mongo"]) == {
        "tags": {"$all": ["python", "mongo"]}
    }
    assert Size("tags", 3) == {"tags": {"$size": 3}}


def test_geo_intersects_and_within():
    assert GeoIntersects("area", geo_type="Polygon", coordinates=TRIANGLE) == {
        "area": {
            "$geoIntersects": {
                "$geometry": {"type": "Polygon", "coordinates": TRIANGLE}
            }
        }
    }
    within = GeoWithin(
        "area", geo_type=GeoWithinTypes.POLYGON, coordinates=BOX
    )
    assert within == {
        "area": {
            "$geoWithin": {
                "$geometry": {"type": "Polygon", "coordinates": BOX}
            }
        }
    }


def test_near_and_near_sphere():
    for operator_class, operator in (
        (Near, "$near"),
        (NearSphere, "$nearSphere"),
    ):
        q = operator_class(
            "location",
            longitude=13.4,
            latitude=52.5,
            max_distance=800,
            min_distance=50,
        )
        assert q == {
            "location": {
                operator: {
                    "$geometry": {
                        "type": "Point",
                        "coordinates": [13.4, 52.5],
                    },
                    "$maxDistance": 800,
                    "$minDistance": 50,
                }
            }
        }
