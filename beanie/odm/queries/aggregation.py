"""The path of Beanie 2 `beanie.odm.queries.aggregation`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.queries import AggregationQuery

warn_old_module("beanie.odm.queries.aggregation")

__all__ = [
    "AggregationQuery",
]
