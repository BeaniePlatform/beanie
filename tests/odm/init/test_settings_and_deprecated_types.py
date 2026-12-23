"""Settings models (`ItemSettings`, `DocumentSettings`, `ViewSettings`,
`TimeSeriesConfig`, `Granularity`) defaults, mutable-default isolation,
deprecated option names, and direct callability of `BsonBinary`."""

from datetime import timedelta

import bson
import pydantic
import pytest

from beanie._deprecation import deprecation_text
from beanie._odm.cache import LRUCache
from beanie._odm.settings.base import ItemSettings
from beanie._odm.settings.document import DocumentSettings
from beanie._odm.settings.timeseries import Granularity, TimeSeriesConfig
from beanie._odm.settings.view import ViewSettings
from beanie.fields import BsonBinary

pytestmark = pytest.mark.unit


def test_item_settings_defaults():
    settings = ItemSettings()
    assert settings.name is None
    assert settings.use_cache is False
    assert settings.cache_capacity == 32
    assert settings.cache_expiration_time == timedelta(minutes=10)
    assert settings.cache_backend is None
    assert settings.bson_encoders == {}
    assert settings.projection is None
    assert settings.max_nesting_depths_per_field == {}
    assert settings.max_nesting_depth == 3
    assert settings.attached_database is None
    assert settings.attached_collection is None
    assert settings.class_key == "_class_id"
    assert settings.class_value is None
    assert settings.is_root is False


def test_item_settings_mutable_defaults_are_not_shared():
    first = ItemSettings()
    second = ItemSettings()
    first.bson_encoders[int] = str
    first.max_nesting_depths_per_field["owner"] = 1
    assert second.bson_encoders == {}
    assert second.max_nesting_depths_per_field == {}


def test_item_settings_accept_arbitrary_types():
    backend = LRUCache(capacity=4, expiration_time=timedelta(seconds=5))
    settings = ItemSettings(cache_backend=backend)
    assert settings.cache_backend is backend


def test_document_settings_defaults():
    settings = DocumentSettings()
    assert settings.use_state_management is False
    assert settings.state_management_replace_objects is False
    assert settings.state_management_save_previous is False
    assert settings.validate_on_save is False
    assert settings.use_revision is False
    assert settings.use_soft_delete is False
    assert not hasattr(settings, "single_root_inheritance")
    assert settings.indexes == []
    assert settings.merge_indexes is False
    assert settings.timeseries is None
    assert settings.search_indexes == []
    assert settings.auto_embed is True
    assert settings.keep_nulls is True


def test_document_settings_keep_the_item_defaults():
    settings = DocumentSettings()
    assert settings.name is None
    assert settings.cache_capacity == 32
    assert settings.class_key == "_class_id"
    assert settings.max_nesting_depth == 3


def test_document_settings_lists_are_not_shared():
    first = DocumentSettings()
    second = DocumentSettings()
    first.indexes.append("a")
    first.search_indexes.append("b")
    assert second.indexes == []
    assert second.search_indexes == []


def test_view_settings_hold_source_and_pipeline():
    pipeline = [{"$match": {"price": {"$gt": 5}}}]
    settings = ViewSettings(source="shop_items", pipeline=pipeline)
    assert settings.source == "shop_items"
    assert settings.pipeline == pipeline
    assert settings.use_cache is False
    assert settings.max_nesting_depth == 3


def test_view_settings_need_source_and_pipeline():
    with pytest.raises(pydantic.ValidationError) as caught:
        ViewSettings.model_validate({})
    assert {err["loc"] for err in caught.value.errors()} == {
        ("source",),
        ("pipeline",),
    }


def test_granularity_values():
    assert [item.value for item in Granularity] == [
        "seconds",
        "minutes",
        "hours",
    ]
    assert Granularity.HOURS == "hours"


@pytest.mark.parametrize(
    "old_name,expected",
    [
        ("seconds", Granularity.SECONDS),
        ("minutes", Granularity.MINUTES),
        ("hours", Granularity.HOURS),
    ],
)
def test_granularity_lowercase_names_warn_and_resolve(old_name, expected):
    with pytest.warns(DeprecationWarning, match=f"Granularity.{old_name}"):
        assert getattr(Granularity, old_name) is expected


def test_time_series_config_defaults():
    config = TimeSeriesConfig(time_field="at")
    assert config.time_field == "at"
    assert config.meta_field is None
    assert config.granularity is None
    assert config.bucket_max_span_seconds is None
    assert config.bucket_rounding_seconds is None
    assert config.expire_after_seconds is None
    assert config.__dict__["bucket_rounding_second"] is None


def test_time_series_config_needs_a_time_field():
    with pytest.raises(pydantic.ValidationError) as caught:
        TimeSeriesConfig.model_validate({})
    assert {err["loc"] for err in caught.value.errors()} == {("time_field",)}


def test_build_query_with_only_the_time_field():
    config = TimeSeriesConfig(time_field="at")
    assert config.build_query("readings") == {
        "name": "readings",
        "timeseries": {"timeField": "at"},
    }


def test_build_query_with_every_setting():
    config = TimeSeriesConfig(
        time_field="at",
        meta_field="sensor",
        granularity=Granularity.MINUTES,
        bucket_max_span_seconds=7200,
        bucket_rounding_seconds=3600,
        expire_after_seconds=86400,
    )
    assert config.build_query("readings") == {
        "name": "readings",
        "timeseries": {
            "timeField": "at",
            "metaField": "sensor",
            "granularity": "minutes",
            "bucketMaxSpanSeconds": 7200,
            "bucketRoundingSeconds": 3600,
        },
        "expireAfterSeconds": 86400,
    }


def test_build_query_keeps_zero_and_empty_text_as_values():
    config = TimeSeriesConfig(
        time_field="at",
        meta_field="",
        bucket_max_span_seconds=0,
        bucket_rounding_seconds=0,
        expire_after_seconds=0,
    )
    assert config.build_query("readings") == {
        "name": "readings",
        "timeseries": {
            "timeField": "at",
            "metaField": "",
            "bucketMaxSpanSeconds": 0,
            "bucketRoundingSeconds": 0,
        },
        "expireAfterSeconds": 0,
    }


def test_build_query_takes_the_old_rounding_name_when_it_is_the_only_one():
    with pytest.warns(DeprecationWarning, match="bucket_rounding_second"):
        config = TimeSeriesConfig(time_field="at", bucket_rounding_second=60)
    query = config.build_query("readings")
    assert query["timeseries"]["bucketRoundingSeconds"] == 60


def test_two_values_for_the_rounding_are_an_error():
    with pytest.raises(pydantic.ValidationError, match="two values"):
        TimeSeriesConfig(
            time_field="at",
            bucket_rounding_second=60,
            bucket_rounding_seconds=120,
        )


def test_old_rounding_name_has_the_same_deprecation_message():
    field = TimeSeriesConfig.model_fields["bucket_rounding_second"]
    assert field.deprecation_message == deprecation_text(
        "TimeSeriesConfig.bucket_rounding_second",
        "TimeSeriesConfig.bucket_rounding_seconds",
    )


def test_bson_binary_can_be_called_like_bson_binary():
    assert BsonBinary(b"abc") == bson.Binary(b"abc")
