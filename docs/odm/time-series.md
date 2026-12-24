# Time series

A time series collection is a MongoDB collection built for measurements that arrive over time, such as sensor readings or metrics. MongoDB stores them in a compact way and queries them fast by time.

## Define a time series document

Set `timeseries` in `Settings` to a `TimeSeriesConfig`. `time_field` is required. It names the field with the time of the measurement.

```python
from datetime import datetime

from beanie import Document, DocumentConfig
from beanie.settings import Granularity, TimeSeriesConfig


class Reading(Document):
    ts: datetime
    sensor: str
    value: float

    beanie_config = DocumentConfig(
        timeseries=TimeSeriesConfig(
            time_field="ts",
            meta_field="sensor",
            granularity=Granularity.MINUTES,
            expire_after_seconds=86400,
        )
    )
```

`init_beanie()` creates the collection as a time series collection when it does not exist yet.

```python
await init_beanie(database=client.shop, document_models=[Reading])
```

## Options

| Option | Meaning |
|---|---|
| `time_field` | The field with the time. Required. It must hold a date. |
| `meta_field` | The field that describes the source of the measurement, such as a sensor id. MongoDB groups measurements by it. |
| `granularity` | How far apart measurements usually are: `Granularity.SECONDS`, `Granularity.MINUTES` or `Granularity.HOURS`. |
| `bucket_max_span_seconds` | The longest time one internal bucket may cover. Use it together with `bucket_rounding_seconds`. |
| `bucket_rounding_seconds` | The rounding of the start time of a bucket. Use it together with `bucket_max_span_seconds`. |
| `expire_after_seconds` | MongoDB deletes a measurement this long after its time. |

Use either `granularity` or the two `bucket_...` options, not both. MongoDB refuses to create the collection with both and raises `OperationFailure`.

The old name `bucket_rounding_second` still works, but it is deprecated: it warns when the setting is made. Use `bucket_rounding_seconds`. If both names are given with two different values, the setting raises `UsageError` (the new name used to win without a word); the same value under both names only warns.

## Write and read

Insert and find work as with any document.

```python
from datetime import datetime, timedelta, timezone

now = datetime.now(timezone.utc)
for i in range(5):
    await Reading(
        ts=now - timedelta(minutes=i),
        sensor="s1" if i % 2 else "s2",
        value=i,
    ).insert()

readings = await Reading.find(Reading.sensor == "s1").sort("-ts").to_list()
# values 1.0 and 3.0, newest first

await Reading.avg(Reading.value)   # 2.0
await Reading.count()              # 5
```

## Limits

- MongoDB does not allow upserts or single-document replacements in a time series collection. `save()` is refused on time series documents (both new and existing) and raises `NotSupportedError` with the hint `"Use insert()."`. Use `insert()` or `insert_many()` to add measurements. For other writes (updates and deletes), the database decides what is allowed on your MongoDB version (see the MongoDB documentation); when the server refuses, the error is raised as `OperationFailure` that is also an `ExternalError` (the original error is in `__cause__`), like for every other write.
- A delete with a query works on MongoDB 8.0:

  ```python
  await Reading.find(Reading.sensor == "s1").delete()
  ```

- `init_beanie()` does not change an existing collection. If the existing collection is not a time series collection or has mismatched time series options, `init_beanie()` raises `InitError`. If you change the options in your code, create a new collection or drop the old one.
- `fast_start=True` does not work with time series documents and raises `NotSupportedError`, see [Initialization](init.md).
