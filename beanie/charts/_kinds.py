"""The kinds the charts name: what a chart is, and what its x values are."""

from enum import StrEnum


class ChartKind(StrEnum):
    """
    What a chart is. The words are the ones the page and the script read
    (`data-beanie-chart`, `type` of the spec). `multiples` takes `LINE`,
    `AREA` or `BAR` for its panels.
    """

    LINE = "line"
    AREA = "area"
    BAR = "bar"
    BARH = "barh"
    HISTOGRAM = "histogram"
    FUNNEL = "funnel"
    HEATMAP = "heatmap"
    SCATTER = "scatter"
    BUBBLE = "bubble"
    MULTIPLES = "multiples"


class AxisKind(StrEnum):
    """What the x values of a chart are: dates, numbers or names."""

    TIME = "time"
    NUMBER = "number"
    CATEGORY = "category"


class AxisFloor(StrEnum):
    """How the lower end of a value axis is anchored."""

    ZERO = "zero"
    DATA = "data"


class StackMode(StrEnum):
    """How series are stacked on a line, area or bar chart."""

    NONE = "none"
    STACK = "stack"
    PERCENT = "percent"


class SeriesRole(StrEnum):
    """Visual emphasis role of a series in a chart."""

    ACCENT = "accent"
    CONTEXT = "context"
    PLAIN = "plain"
