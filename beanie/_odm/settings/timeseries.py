from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import BaseModel, Field, model_validator

from beanie._deprecation import (
    OldMember,
    deprecation_text,
    warn_deprecated,
)
from beanie.exceptions import UsageError


class Granularity(StrEnum):
    """
    A hint for MongoDB about how close in time the measurements of a time
    series collection are: `SECONDS`, `MINUTES` or `HOURS`. The lower case
    names of Beanie 2 (`seconds`, `minutes`, `hours`) still work and warn.
    """

    SECONDS = "seconds"
    MINUTES = "minutes"
    HOURS = "hours"
    seconds = OldMember("Granularity.seconds", "SECONDS")
    minutes = OldMember("Granularity.minutes", "MINUTES")
    hours = OldMember("Granularity.hours", "HOURS")


class TimeSeriesConfig(BaseModel):
    """
    The settings of a time series collection, a collection built for
    measurements that arrive over time.

    `time_field` holds the time of a measurement and is required.
    `meta_field` holds the source of the measurements. The remaining fields
    tune how MongoDB groups measurements into buckets and when it removes
    old ones (`expire_after_seconds`).
    """

    time_field: str
    meta_field: str | None = None
    granularity: Granularity | None = None
    bucket_max_span_seconds: int | None = None
    bucket_rounding_second: Annotated[
        int | None,
        Field(
            deprecated=deprecation_text(
                "TimeSeriesConfig.bucket_rounding_second",
                "TimeSeriesConfig.bucket_rounding_seconds",
            )
        ),
    ] = None
    bucket_rounding_seconds: int | None = None
    expire_after_seconds: int | None = None

    @model_validator(mode="after")
    def _check_the_old_rounding_name(self) -> Self:
        # `Field(deprecated=...)` warns only when the attribute is read, and
        # `build_query` reads it from the instance dict, so the old name is
        # told about here, when the setting is made.
        old = self.__dict__.get("bucket_rounding_second")
        if old is None:
            return self
        new = self.bucket_rounding_seconds
        if new is not None and new != old:
            raise UsageError(
                "TimeSeriesConfig got bucket_rounding_second="
                f"{old} and bucket_rounding_seconds={new}, two values for "
                "one option",
                hint="Remove bucket_rounding_second and keep "
                "bucket_rounding_seconds.",
            )
        warn_deprecated(
            "TimeSeriesConfig.bucket_rounding_second",
            "TimeSeriesConfig.bucket_rounding_seconds",
            stacklevel=3,
        )
        return self

    def build_query(self, collection_name: str) -> dict[str, Any]:
        """
        Return the options used to create the collection.

        They hold the collection `name`, a `timeseries` dict and, when it is
        set, `expireAfterSeconds`. Unset options (None) are omitted, while
        zero and an empty string are kept as real values.

        :param collection_name: name of the collection to create
        :return: a dict to pass as keyword arguments to `create_collection`
        """
        # The deprecated field is read from the instance dict, because
        # normal access would raise a deprecation warning.
        old_rounding = self.__dict__.get("bucket_rounding_second")
        # When both names are set, the new one takes precedence.
        rounding = (
            self.bucket_rounding_seconds
            if self.bucket_rounding_seconds is not None
            else old_rounding
        )
        options: dict[str, Any] = {
            "timeField": self.time_field,
            "metaField": self.meta_field,
            "granularity": self.granularity,
            "bucketMaxSpanSeconds": self.bucket_max_span_seconds,
            "bucketRoundingSeconds": rounding,
        }
        query: dict[str, Any] = {
            "name": collection_name,
            "timeseries": {
                key: value
                for key, value in options.items()
                if value is not None
            },
        }
        if self.expire_after_seconds is not None:
            query["expireAfterSeconds"] = self.expire_after_seconds
        return query
