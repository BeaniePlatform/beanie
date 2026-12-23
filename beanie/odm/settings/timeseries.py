"""The path of Beanie 2 `beanie.odm.settings.timeseries`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.settings import Granularity, TimeSeriesConfig

warn_old_module("beanie.odm.settings.timeseries")

__all__ = [
    "Granularity",
    "TimeSeriesConfig",
]
