from abc import ABC
from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from beanie._deprecation import OldMember
from beanie._odm.operators.find import (
    BaseFindOperator,
    is_number,
    is_sequence,
    refuse_bad_field,
)
from beanie.exceptions import QueryError


def _check_geo_shape(name: str, geo_type: Any, coordinates: Any) -> None:
    if not isinstance(geo_type, str):
        raise QueryError(
            f"{name} geo_type must be a str, got {type(geo_type).__name__}",
            hint="Pass a GeoJSON shape name as geo_type, for example 'Polygon'.",
        )
    if not geo_type:
        raise QueryError(
            f"{name} geo_type cannot be empty",
            hint="Pass a GeoJSON shape name as geo_type, for example 'Polygon'.",
        )
    if not is_sequence(coordinates):
        raise QueryError(
            f"{name} coordinates must be a sequence, got {type(coordinates).__name__}",
            hint="Pass coordinates as a list or tuple of positions.",
        )


def _check_box_corner(param: str, corner: Any) -> None:
    hint = "Pass each corner as [longitude, latitude] with two numbers."
    if not is_sequence(corner):
        raise QueryError(
            f"Box {param} must be a 2-number [longitude, latitude] sequence, "
            f"got {type(corner).__name__}",
            hint=hint,
        )
    if len(corner) != 2:
        raise QueryError(
            f"Box {param} must have exactly 2 numbers, got {len(corner)}",
            hint=hint,
        )
    for coord in corner:
        if not is_number(coord):
            raise QueryError(
                f"Box {param} coordinates must be numbers, got {type(coord).__name__}",
                hint=hint,
            )


Position = Sequence[float]
"""One point: longitude first, then latitude."""

PolygonCoordinates = Sequence[Sequence[Position]]
"""A Polygon: a list of rings, a ring is a list of positions."""

MultiPolygonCoordinates = Sequence[PolygonCoordinates]
"""A MultiPolygon: a list of Polygons."""

GeometryCoordinates = (
    Position
    | Sequence[Position]
    | PolygonCoordinates
    | MultiPolygonCoordinates
)
"""The coordinates of any GeoJSON shape: the depth depends on its type."""


class BaseFindGeospatialOperator(BaseFindOperator, ABC): ...


class GeoIntersects(BaseFindGeospatialOperator):
    """
    `$geoIntersects` matches documents whose GeoJSON field intersects a
    given shape. The field needs a geospatial index (`pymongo.GEOSPHERE`).

    Example:

    ```python
    class Park(Document):
        area: dict

        class Settings:
            indexes = [[("area", pymongo.GEOSPHERE)]]

    GeoIntersects(
        Park.area, geo_type="Polygon", coordinates=[[[10, 10], [10, 14], [14, 10], [10, 10]]]
    )
    ```

    The operator produces:

    ```python
    {
        "area": {
            "$geoIntersects": {
                "$geometry": {
                    "type": "Polygon",
                    "coordinates": [[[10, 10], [10, 14], [14, 10], [10, 10]]],
                }
            }
        }
    }
    ```

    :param field: the GeoJSON field
    :param geo_type: the GeoJSON type of the shape, for example `"Polygon"`
    :param coordinates: the coordinates of the shape: the depth depends on
        its type (a Polygon is a list of rings of positions)

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/geoIntersects/>
    """

    def __init__(self, field, geo_type: str, coordinates: GeometryCoordinates):
        refuse_bad_field("GeoIntersects", field)
        _check_geo_shape("GeoIntersects", geo_type, coordinates)
        self._hold(field=field)
        self._hold(geo_type=geo_type)
        self._hold(coordinates=coordinates)


class GeoWithinTypes(StrEnum):
    """The GeoJSON shape of a `GeoWithin`. The mixed case names of Beanie 2
    (`Polygon`, `MultiPolygon`) still work and warn; the stored values do not
    change."""

    POLYGON = "Polygon"
    MULTI_POLYGON = "MultiPolygon"
    Polygon = OldMember("GeoWithinTypes.Polygon", "POLYGON")
    MultiPolygon = OldMember("GeoWithinTypes.MultiPolygon", "MULTI_POLYGON")


class GeoWithin(BaseFindGeospatialOperator):
    """
    `$geoWithin` matches documents whose GeoJSON field lies entirely
    inside a given shape. The field needs a geospatial index
    (`pymongo.GEOSPHERE`).

    Example:

    ```python
    class Park(Document):
        area: dict

        class Settings:
            indexes = [[("area", pymongo.GEOSPHERE)]]

    GeoWithin(
        Park.area, geo_type=GeoWithinTypes.POLYGON, coordinates=[[[2, 2], [2, 9], [8, 9], [8, 2], [2, 2]]]
    )
    ```

    The operator produces:

    ```python
    {
        "area": {
            "$geoWithin": {
                "$geometry": {
                    "type": "Polygon",
                    "coordinates": [[[2, 2], [2, 9], [8, 9], [8, 2], [2, 2]]],
                }
            }
        }
    }
    ```

    :param field: the GeoJSON field
    :param geo_type: the shape type, `"Polygon"` or `"MultiPolygon"`
        (see `GeoWithinTypes`)
    :param coordinates: the coordinates of the shape: a list of rings for a
        Polygon, a list of such lists for a MultiPolygon

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/geoWithin/>
    """

    def __init__(
        self,
        field,
        geo_type: GeoWithinTypes,
        coordinates: PolygonCoordinates | MultiPolygonCoordinates,
    ):
        refuse_bad_field("GeoWithin", field)
        _check_geo_shape("GeoWithin", geo_type, coordinates)
        self._hold(field=field)
        self._hold(geo_type=geo_type)
        self._hold(coordinates=coordinates)


class Box(BaseFindGeospatialOperator):
    """
    `$box` matches documents whose coordinates lie inside a rectangle
    defined by `lower_left` and `upper_right` corners within `$geoWithin`.

    :param field: the coordinate field
    :param lower_left: lower-left corner as `[longitude, latitude]`
    :param upper_right: upper-right corner as `[longitude, latitude]`
    """

    lower_left: Any
    upper_right: Any

    def __init__(
        self, field, lower_left: list[float], upper_right: list[float]
    ):
        refuse_bad_field("Box", field)
        _check_box_corner("lower_left", lower_left)
        _check_box_corner("upper_right", upper_right)
        self._hold(field=field)
        self._hold(lower_left=lower_left)
        self._hold(upper_right=upper_right)

    @property
    def coordinates(self) -> list[list[float]]:
        """The two corners as `[lower_left, upper_right]`."""
        return [self.lower_left, self.upper_right]


class Near(BaseFindGeospatialOperator):
    """
    `$near` matches documents close to a point and returns them nearest
    first. The field needs a geospatial index (`pymongo.GEOSPHERE`).

    Example:

    ```python
    class Cafe(Document):
        location: dict

        class Settings:
            indexes = [[("location", pymongo.GEOSPHERE)]]

    Near(Cafe.location, longitude=13.4, latitude=52.5,
         max_distance=800, min_distance=50)
    ```

    The operator produces:

    ```python
    {"location": {"$near": {"$geometry": {"type": "Point", "coordinates": [13.4, 52.5]},
                            "$maxDistance": 800, "$minDistance": 50}}}
    ```

    :param field: the GeoJSON field
    :param longitude: longitude of the point
    :param latitude: latitude of the point
    :param max_distance: farthest distance in meters; None sends no
        limit, 0 is sent as a limit of 0
    :param min_distance: nearest distance in meters; None sends no
        limit, 0 is sent as a limit of 0

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/near/>
    """

    operator = "$near"

    def __init__(
        self,
        field,
        longitude: float,
        latitude: float,
        max_distance: float | None = None,
        min_distance: float | None = None,
    ):
        name = type(self).__name__
        refuse_bad_field(name, field)
        for param, value in (
            ("longitude", longitude),
            ("latitude", latitude),
        ):
            if not is_number(value):
                raise QueryError(
                    f"{name} {param} must be a number, got {type(value).__name__}",
                    hint=f"Pass {param} as a float or int.",
                )
        for param, dist in (
            ("max_distance", max_distance),
            ("min_distance", min_distance),
        ):
            if dist is not None:
                if not is_number(dist):
                    raise QueryError(
                        f"{name} {param} must be a non-negative number or None, "
                        f"got {type(dist).__name__}",
                        hint=f"Pass {param} as a non-negative number in meters, or None.",
                    )
                if dist < 0:
                    raise QueryError(
                        f"{name} {param} must be non-negative, got {dist!r}",
                        hint=f"Pass {param} as 0 or a positive number in meters, or None.",
                    )
        self._hold(field=field)
        self._hold(longitude=longitude)
        self._hold(latitude=latitude)
        self._hold(max_distance=max_distance)
        self._hold(min_distance=min_distance)


class NearSphere(Near):
    """
    `$nearSphere` works like `$near`, with the distances measured on a
    sphere. The field needs a geospatial index (`pymongo.GEOSPHERE`).

    Example:

    ```python
    class Cafe(Document):
        location: dict

        class Settings:
            indexes = [[("location", pymongo.GEOSPHERE)]]

    NearSphere(Cafe.location, longitude=13.4, latitude=52.5,
               max_distance=800, min_distance=50)
    ```

    The operator produces:

    ```python
    {"location": {"$nearSphere": {"$geometry": {"type": "Point", "coordinates": [13.4, 52.5]},
                                  "$maxDistance": 800, "$minDistance": 50}}}
    ```

    :param field: the GeoJSON field
    :param longitude: longitude of the point
    :param latitude: latitude of the point
    :param max_distance: farthest distance in meters; None sends no
        limit, 0 is sent as a limit of 0
    :param min_distance: nearest distance in meters; None sends no
        limit, 0 is sent as a limit of 0

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/nearSphere/>
    """

    operator = "$nearSphere"
