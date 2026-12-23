# Time series

A time series is a set of rows ordered by a time field, often one series for each key (a ticker, a sensor, a customer). Real series have holes: a day with no document, a value that is null. Frame has the steps to close the holes and to compute over the ordered rows. This page puts them in the order you use them. Every result comes from a run on a real database.

The data, one document for each price:

```python
import datetime

from beanie import Document, agg


class Price(Document):
    ticker: str
    day: datetime.datetime
    price: float | None = None
```

| ticker | day (March 2026) | price |
|---|---|---|
| A | 1 | 10.0 |
| A | 2 | 12.0 |
| A | 4 | 11.0 |
| A | 5 | null |
| B | 2 | 100.0 |
| B | 5 | 103.0 |

A has no row for day 3 and a null price on day 5. B starts on day 2 and has no rows for days 3 and 4.

## The order of the steps

1. `time_bucket()` when you want a coarser series (a week, a month). See [below](#weeks-and-months).
2. `densify()` adds the rows that are missing.
3. `forward_fill()`, `backward_fill()` or `fill_null()` fill the empty values.
4. Windows (`.over(...)`) compute over the ordered rows: moving averages, changes, running totals.

Do them in this order. A window over a series with holes counts the rows it has, not the days that passed.

## Add the missing rows: densify

```python
dense = Price.find().frame().densify(
    "day", step=1, unit="day", partition_by="ticker"
)
# A: days 1, 2, 3, 4, 5      (day 3 is new)
# B: days 2, 3, 4, 5         (days 3 and 4 are new)
```

Each ticker is filled between its own first and last day, so B does not get a day 1. A new row has the `day` and the `ticker` only. Its `price` is missing, not null.

## Fill the empty values

A new row has no price. `forward_fill` carries the last known price over, in the order of `sort`, inside each `partition_by`:

```python
filled = dense.forward_fill("price", sort="day", partition_by="ticker")
# A: 10.0, 12.0, 12.0, 11.0, 11.0     (day 3 gets 12.0, the null of day 5 gets 11.0)
# B: 100.0, 100.0, 100.0, 103.0
```

`forward_fill` closes a missing field and a null the same way. The two other ways:

- `backward_fill` takes the next known value instead. On the same data A is `10.0, 12.0, 11.0, 11.0, None`: day 3 gets 11.0, and the null on day 5 stays null because nothing follows it.
- `fill_null(price=0)` puts a fixed value in every gap: `10.0, 12.0, 0, 11.0, 0`. Use it for counts and totals, where "nothing happened" is 0. Use `forward_fill` for levels such as a price or a temperature, where "no news" means "the same as before".

A gap with nothing before it stays null with `forward_fill`. MongoDB sorts the rows to fill them, and in the runs here they came back by ticker and day, but nothing promises it. Add your own `.sort("ticker", "day")` when the order matters to you.

## Windows by rows and by days

`agg.Rows(-2, 0)` is the row itself and the two rows before it. `agg.Range(-2, 0, unit="day")` is the rows of the last three days. On a series with holes they differ. This is A before `densify`:

```python
Price.find().frame().filter(Price.ticker == "A").with_columns(
    rows3=agg.Avg("price").over(sort="day", window=agg.Rows(-2, 0)),
    days3=agg.Avg("price").over(
        sort="day", window=agg.Range(-2, 0, unit="day")
    ),
)
# day 1: price 10.0    rows3 10.0   days3 10.0
# day 2: price 12.0    rows3 11.0   days3 11.0
# day 4: price 11.0    rows3 11.0   days3 11.5     (days 2 and 4, day 3 has no row)
# day 5: price None    rows3 11.5   days3 11.0     (days 4 and 5, the null is not counted)
```

`Avg` skips a null. If you want the same number of days in every window, `densify` first, so that rows and days are the same thing. See [Analysis](analysis.md) for the windows.

On the filled series the average of the last 3 days per ticker is:

```python
filled.with_columns(
    m=agg.Avg("price").over(
        partition_by="ticker",
        sort="day",
        window=agg.Range(-2, 0, unit="day"),
    )
)
# A: 10.0, 11.0, 11.33, 11.67, 11.33
# B: 100.0, 100.0, 100.0, 101.0
```

## The change from the day before

`agg.Shift(field, -1)` reads the value of the row before. Make it a column, then compute with it:

```python
(
    filled.with_columns(
        prev=agg.Shift("price", -1).over(partition_by="ticker", sort="day")
    ).with_columns(
        change=agg.Col("price") - agg.Col("prev"),
        pct=(agg.Col("price") - agg.Col("prev")) / agg.Col("prev"),
    )
)
# A day 2: price 12.0  prev 10.0  change 2.0   pct 0.2
# A day 4: price 11.0  prev 12.0  change -1.0  pct -0.083
# B day 5: price 103.0 prev 100.0 change 3.0   pct 0.03
```

The first row of each ticker has no previous row, so `prev`, `change` and `pct` are `None` there.

## Smoothing

The exponential moving average weighs newer rows more. Give `alpha`, the weight of the newest row, or `n`, a number of periods:

```python
filled.with_columns(
    ema=agg.ExpMovingAvg("price", alpha=0.5).over(
        sort="day", partition_by="ticker"
    )
)
# A: 10.0, 11.0, 11.5, 11.25, 11.125
# B: 100.0, 100.0, 100.0, 101.5
```

It always starts at the first row of the partition and takes no `window`. Run it on a filled series: on rows with a null price it just keeps the last average.

## Weeks and months

`time_bucket` cuts a date to a unit and groups by it. Go from days to weeks before the fill and the windows, and use the coarse series from there on:

```python
await (
    Price.find()
    .frame()
    .time_bucket(Price.day, "week")
    .agg(avg=agg.Avg("price"))
    .sort("bucket")
    .to_list()
)
# {"bucket": datetime(2026, 3, 1), "avg": 47.2}     (a null is skipped: 236 / 5)
```

Weeks start on Sunday in UTC. `densify` the buckets with `unit="week"` when a week can be empty, as in the daily case.

## Hand the series to pandas or Polars

```python
table = await (
    filled.sort("ticker", "day").to_pandas()
)
```

A row that `densify` made has no `id`, so that column is null in those rows. Take the columns you want first with `select("ticker", "day", "price")`; `select` keeps `_id`, so add `.drop("_id")` to leave the column out.

## Things to know

- **Order of the steps.** `densify`, then the fill, then the windows. A window before the fill does not see the filled values.
- **`bounds="full"` and MongoDB 8.0.** `densify(..., partition_by=..., bounds="full")` gives every partition the range of all rows. On MongoDB 8.0.30 a partition that starts later than the others gets its first existing row twice in that case (B above would have day 2 two times). On 6.0.28 it does not. This is the server, not Beanie. For the same range in every partition give the range yourself: `bounds=(datetime(2026, 3, 1), datetime(2026, 3, 5))`. The default (each partition spans its own rows) is not affected.
- **One sort field.** A window by value (`Range`) needs one sort field that holds numbers or dates. A sort by `_id` is refused by MongoDB.
- **Dates need a unit.** `densify("day", step=1)` on a model field of type `datetime` raises `QueryError` when you write it (`'day' is a date field, densify needs a unit`), give `unit="day"`. On a number field a `unit` is an error too (`'value' is a number field, a unit is only for dates`). For a column that a step made, or a text path, the type is not known and MongoDB decides when the Frame runs.
- **Median and percentile in a window** need MongoDB 7.0.
- **No fixed order.** Without a `sort()` at the end the rows of a grouped or windowed result come back in no promised order.
