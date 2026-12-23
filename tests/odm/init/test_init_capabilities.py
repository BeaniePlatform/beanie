"""What each kind of collection allows: a `Document` allows read and write; a
`View` allows read only and refuses writes with `NotSupportedError`; a
time-series `Document` allows both (the server decides what writes it accepts)."""

import pytest

from beanie import Document, View
from beanie._odm.enums import ModelType
from beanie._odm.queries.capabilities import (
    CAPABILITIES,
    allows,
    refuse_write,
)
from beanie.exceptions import NotSupportedError
from beanie.settings import TimeSeriesConfig

pytestmark = pytest.mark.unit


class Article(Document):
    title: str


class MetricReading(Document):
    recorded_at: str
    value: int = 0

    class Settings:
        timeseries = TimeSeriesConfig(time_field="recorded_at")


class ArticleSummaryView(View):
    title: str

    class Settings:
        source = Article
        pipeline: list = []


def test_capabilities_table_covers_every_model_type():
    assert set(CAPABILITIES) == set(ModelType)
    assert CAPABILITIES[ModelType.Document] == {"read", "write"}
    assert CAPABILITIES[ModelType.View] == {"read"}


def test_view_allows_reading_only():
    assert allows(ArticleSummaryView, "read")
    assert not allows(ArticleSummaryView, "write")


def test_document_and_time_series_allow_read_and_write():
    for model in (Article, MetricReading):
        assert allows(model, "read")
        assert allows(model, "write")


def test_write_on_view_is_refused_with_kind_in_message():
    with pytest.raises(NotSupportedError, match="is a view") as caught:
        refuse_write(ArticleSummaryView, "delete")

    assert caught.value.beanie_hint


def test_time_series_write_is_not_refused_by_beanie():
    refuse_write(MetricReading, "update")
    refuse_write(MetricReading, "delete")
