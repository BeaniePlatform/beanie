"""The coordinates of `GeoWithin` and `GeoIntersects` are as deep as the shape
needs: a polygon is a list of rings, a ring is a list of positions, a position
is a list of numbers; a multi polygon is one level deeper. The checkers read
this file: a wrong hint is an error here."""

from beanie.operators import GeoIntersects, GeoWithin, GeoWithinTypes

POLYGON = [[[2, 2], [2, 9], [8, 9], [8, 2], [2, 2]]]
MULTI_POLYGON = [POLYGON, [[[20, 20], [20, 29], [28, 29], [20, 20]]]]
RING_OF_FLOATS: list[list[list[float]]] = [
    [[2.5, 2.5], [2.5, 9.5], [8.5, 9.5], [2.5, 2.5]]
]
RING_OF_INTS: list[list[list[int]]] = [[[2, 2], [2, 9], [8, 9], [2, 2]]]


def check_geo_within_takes_a_polygon() -> GeoWithin:
    return GeoWithin(
        "area", geo_type=GeoWithinTypes.POLYGON, coordinates=POLYGON
    )


def check_geo_within_takes_a_multi_polygon() -> GeoWithin:
    return GeoWithin(
        "area",
        geo_type=GeoWithinTypes.MULTI_POLYGON,
        coordinates=MULTI_POLYGON,
    )


def check_geo_within_takes_a_list_of_ints_or_floats() -> list[GeoWithin]:
    return [
        GeoWithin(
            "area",
            geo_type=GeoWithinTypes.POLYGON,
            coordinates=RING_OF_FLOATS,
        ),
        GeoWithin(
            "area", geo_type=GeoWithinTypes.POLYGON, coordinates=RING_OF_INTS
        ),
    ]


def check_geo_intersects_takes_a_polygon() -> GeoIntersects:
    return GeoIntersects("area", geo_type="Polygon", coordinates=POLYGON)


def check_geo_intersects_takes_a_point_and_a_line() -> list[GeoIntersects]:
    return [
        GeoIntersects("area", geo_type="Point", coordinates=[1, 2]),
        GeoIntersects(
            "area", geo_type="LineString", coordinates=[[1, 2], [3, 4]]
        ),
    ]
