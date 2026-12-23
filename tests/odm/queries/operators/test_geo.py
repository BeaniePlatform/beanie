"""Geospatial query operators (`GeoIntersects`, `GeoWithin`, `GeoWithinTypes`,
`Box`, `Near`, `NearSphere`): compiled filters, immutability, zero-distance
handling, and real MongoDB execution."""

import pymongo
import pytest

from beanie import Document
from beanie.exceptions import UsageError
from beanie.operators import (
    Box,
    GeoIntersects,
    GeoWithin,
    GeoWithinTypes,
    Near,
    NearSphere,
)
from tests.support.database import init

pytestmark = pytest.mark.feature


class Landmark(Document):
    label: str = ""
    coords: dict = {}

    class Settings:
        indexes = [[("coords", pymongo.GEOSPHERE)]]


WEST_POLYGON = [[[12, 40], [12, 44], [16, 44], [16, 40], [12, 40]]]
EAST_POLYGON = [[[22, 40], [22, 44], [26, 44], [26, 40], [22, 40]]]


@pytest.fixture
async def database():
    async with init(Landmark) as database:
        yield database


@pytest.mark.parametrize(
    "operator_cls, geo_type, mongo_op",
    [
        pytest.param(
            GeoIntersects, "Polygon", "$geoIntersects", id="intersects"
        ),
        pytest.param(
            GeoWithin, GeoWithinTypes.POLYGON, "$geoWithin", id="within"
        ),
    ],
)
def test_polygon_operators_compile_geometry_filter(
    operator_cls, geo_type, mongo_op, database
):
    query = operator_cls(
        Landmark.coords,
        geo_type=geo_type,
        coordinates=WEST_POLYGON,
    )
    assert query == {
        "coords": {
            mongo_op: {
                "$geometry": {
                    "type": "Polygon",
                    "coordinates": WEST_POLYGON,
                }
            }
        }
    }


def test_box_compiles_filter_and_exposes_immutable_corners(database):
    lower_left = [5.0, 45.0]
    upper_right = [7.5, 47.5]
    box = Box(
        Landmark.coords,
        lower_left=lower_left,
        upper_right=upper_right,
    )

    assert box == {
        "coords": {"$geoWithin": {"$box": [lower_left, upper_right]}}
    }
    assert box.lower_left == lower_left
    assert box.coordinates == [lower_left, upper_right]

    with pytest.raises(UsageError):
        box.coordinates = [[0.0, 0.0], [1.0, 1.0]]


@pytest.mark.parametrize(
    "operator_cls, mongo_op",
    [
        pytest.param(Near, "$near", id="near"),
        pytest.param(NearSphere, "$nearSphere", id="near-sphere"),
    ],
)
@pytest.mark.parametrize(
    "distance_kwargs, expected_distances",
    [
        pytest.param({}, {}, id="no-distance-bounds"),
        pytest.param(
            {"max_distance": 500},
            {"$maxDistance": 500},
            id="max-positive",
        ),
        pytest.param(
            {"max_distance": 0},
            {"$maxDistance": 0},
            id="max-zero",
        ),
        pytest.param(
            {"min_distance": 25.5},
            {"$minDistance": 25.5},
            id="min-positive-float",
        ),
        pytest.param(
            {"min_distance": 0},
            {"$minDistance": 0},
            id="min-zero",
        ),
        pytest.param(
            {"max_distance": 1200.5, "min_distance": 50},
            {"$maxDistance": 1200.5, "$minDistance": 50},
            id="both-positive",
        ),
        pytest.param(
            {"max_distance": 0, "min_distance": 0},
            {"$maxDistance": 0, "$minDistance": 0},
            id="both-zero",
        ),
        pytest.param(
            {"max_distance": 250, "min_distance": 0},
            {"$maxDistance": 250, "$minDistance": 0},
            id="max-positive-min-zero",
        ),
        pytest.param(
            {"max_distance": 0, "min_distance": 10},
            {"$maxDistance": 0, "$minDistance": 10},
            id="max-zero-min-positive",
        ),
    ],
)
def test_near_operators_compile_point_and_distance_bounds(
    operator_cls, mongo_op, distance_kwargs, expected_distances, database
):
    longitude = 14.25
    latitude = 42.75
    query = operator_cls(
        Landmark.coords,
        longitude=longitude,
        latitude=latitude,
        **distance_kwargs,
    )
    assert query == {
        "coords": {
            mongo_op: {
                "$geometry": {
                    "type": "Point",
                    "coordinates": [longitude, latitude],
                },
                **expected_distances,
            }
        }
    }


async def test_geo_within_and_geo_intersects_query_real_landmarks(database):
    await Landmark.insert_many(
        [
            Landmark(
                label="west_hub",
                coords={"type": "Point", "coordinates": [14.0, 42.0]},
            ),
            Landmark(
                label="east_hub",
                coords={"type": "Point", "coordinates": [24.0, 42.0]},
            ),
            Landmark(
                label="outside",
                coords={"type": "Point", "coordinates": [35.0, 50.0]},
            ),
        ]
    )

    within_polygon = await Landmark.find(
        GeoWithin(
            Landmark.coords,
            geo_type=GeoWithinTypes.POLYGON,
            coordinates=WEST_POLYGON,
        )
    ).to_list()
    assert [doc.label for doc in within_polygon] == ["west_hub"]

    within_multi_polygon = await Landmark.find(
        GeoWithin(
            Landmark.coords,
            geo_type=GeoWithinTypes.MULTI_POLYGON,
            coordinates=[WEST_POLYGON, EAST_POLYGON],
        )
    ).to_list()
    assert sorted(doc.label for doc in within_multi_polygon) == [
        "east_hub",
        "west_hub",
    ]

    intersecting = await Landmark.find(
        GeoIntersects(
            Landmark.coords,
            geo_type="Polygon",
            coordinates=WEST_POLYGON,
        )
    ).to_list()
    assert [doc.label for doc in intersecting] == ["west_hub"]
