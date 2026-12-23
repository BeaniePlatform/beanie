"""The errors of the area `charts`."""

from beanie.exceptions._core import MissingDependencyError, UsageError


class ChartError(UsageError):
    """
    A chart that cannot be drawn: a missing column, a value that is not a
    number, more data than a chart allows, a wrong argument.
    """

    beanie_code = "chart"


class ChartExtraError(ChartError, MissingDependencyError):
    """
    A part of a chart needs an optional extra that is not installed (the PNG
    export needs `pip install 'beanie[charts]'`).
    """

    beanie_code = "chart_extra"
