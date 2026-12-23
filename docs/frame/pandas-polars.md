# Same word, other meaning

Names that Frame shares with pandas or Polars and that do not mean the same thing, or that a pandas habit gets wrong. Each line was found by running the same task in Frame and in pandas and comparing the results. They are lines of text only: Frame prints and logs nothing about them.

| Name | In Frame | In pandas or Polars |
|---|---|---|
| `agg.First`, `agg.Last` | The first and last value of the rows in their order, a null too: `group_by("user").agg(first=agg.First("amount"))` gives `None` when the first row has no amount. | `first()` and `last()` skip nulls. `iloc[0]` and `iloc[-1]` are the same as Frame. |
| `agg.Std`, `agg.StdPop` | `Std` is the sample deviation (divides by n - 1) and `StdPop` the population one (divides by n). | `std()` of pandas is the sample deviation (`ddof=1`) like `Std`; `numpy.std` and `scipy.stats.zscore` are the population one. A z-score made with the other one is off by a constant factor. |
| A week | `time_bucket(..., "week")` and `agg.DateTrunc(..., "week")` start a week on Sunday (MongoDB). For Monday see [Longer patterns](patterns.md#a-week-that-starts-on-monday). | pandas weeks (`W` and `W-SUN`) end on Sunday, ISO weeks and Polars start on Monday. |
| `agg.Weekday` | Monday is 1, Sunday is 7 (`$isoDayOfWeek`). | Polars `dt.weekday()` is the same. pandas `dayofweek` has Monday as 0. |
| `agg.Median` | Exact, like pandas and Polars (47, 48, 49, 50 give 48.5). `agg.Median(field, approximate=True)` is the `$median` of MongoDB (t-digest, one of the values) and needs MongoDB 7.0. | none for the default; the approximate one differs on purpose. |
| `agg.Quantile` | Approximate (`$percentile` with the approximate method) and needs MongoDB 7.0. On small data the number may equal a pandas quantile with `interpolation="lower"`, which is not a promise for other data. | pandas `quantile` interpolates linearly by default. |
| `agg.Rank` | Rows with the same value share the smallest place and the next place is skipped (1, 1, 3). `agg.DenseRank` leaves no gap (1, 1, 2). | The default of pandas `rank()` is the average of the places of the tied rows (1.5, 1.5, 3). `rank(method="min")` is the same as `agg.Rank`. |
| `rename` | The keyword is the old name: `rename(amount="total")`. In `select` and `with_columns` the keyword is the new name: `select(total=Order.amount)`. | pandas `rename(columns={"amount": "total"})` and Polars `rename({"amount": "total"})` also go from the old name to the new one. |
| A running `Max`, `Min`, `Sum` | A null row is skipped: the value on that row is the maximum so far. | `cummax()` leaves a null where it was. |
| A window over no rows | The sum of an empty window is 0, not null (for example `Rows(-3, -1)` on the first row). | `rolling(3).sum().shift(1)` gives NaN on the first row. |
| `agg.DateDiff` | Counts the unit boundaries between the two dates: 23:30 on Monday and 00:30 on Tuesday are one day apart. | `(b - a).dt.days` counts whole days: the same two times give 0. |
| `count` of a field | `agg.Count()` counts rows. `agg.CountDistinct(field)` counts different values, a null included. | `count()` counts values that are not null; `nunique()` skips nulls. |

See also [When to use Frame](when.md) for the difference between a null and a missing field, and [Longer patterns](patterns.md) for the tasks that have no single method yet.
