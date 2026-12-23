"""
The classes put into `Settings`.

    from beanie.settings import TimeSeriesConfig
"""

from beanie._moved import publish
from beanie._odm.settings.timeseries import (
    Granularity,
    TimeSeriesConfig,
)

__all__ = [
    "Granularity",
    "TimeSeriesConfig",
]

publish(__name__, __all__)
