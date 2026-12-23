"""The path of Beanie 2 `beanie.odm.operators.find.geospatial`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import (
    Box,
    GeoIntersects,
    GeoWithin,
    GeoWithinTypes,
    Near,
    NearSphere,
)

warn_old_module("beanie.odm.operators.find.geospatial")

__all__ = [
    "Box",
    "GeoIntersects",
    "GeoWithin",
    "GeoWithinTypes",
    "Near",
    "NearSphere",
]
