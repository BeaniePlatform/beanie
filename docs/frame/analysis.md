# Analysis with Frame

## Metrics on nested objects and arrays

A nested object is reached with a path (`Order.customer.country`) in
`filter`, `group_by` and accumulators. An array of objects is turned into rows
with `.explode()`, then grouped by a path (`Order.items.sku`).

A path through a model is checked when the Frame is built. A name that is not
a field of that model raises `QueryError` with a hint, instead of giving a
pipeline that answers with null:

```python
Order.find().frame().group_by(Order.customer.countri)
# QueryError: Order.customer.countri: no field 'countri' in Customer, did you mean 'country'?
```

For the type checker `Order.customer_id` is an `int`, so the Frame methods take
a field of any type (`join(Customer, left_on=Order.customer_id, ...)` is fine).
One thing cannot be typed: `Order.items.sku` where `items` is `list[Item]`,
because a `list` has no attribute `sku`. Use the text path `"items.sku"` or
`agg.Col("items.sku")` there.

Nothing is checked below a `dict`, an `Any`, a model that allows extra fields
(`extra="allow"`), because their names are free. A path through a `Link` is checked against the linked model in the attribute form (`Order.customer.countri`); a text path below a link (`"customer.countri"`) is not checked. A text path into a nested object is not checked either (`"address.cty"`): only the attribute form (`Order.address.cty`) is. For a name the
model does not know, write the text path (`"customer.countri"`). A subscript with a key
(`Order.meta["x"]`) is only for a field that is a `dict`.

A name given as text, such as `group_by("countri")` or `sort("-totl")`, must be
a field of the model or a column that an earlier step made (`with_columns`, a
join, the keys and names of a `group_by().agg()`, `count`, `rename`). A typo
raises `QueryError` with a hint (`did you mean 'country'?`) and not an empty
group. Beanie follows the columns step by step: after `select` or `group_by`
only the new columns are valid. After `pivot` (its columns come from the data),
`concat`, `raw_stage` and for a model with `extra="allow"` the names are not
known and text is not checked. A text that starts with `$` is refused with `QueryError` wherever a field or column name is expected (`agg.Sum("$total")`, `agg.Upper("$name")`, `agg.Col("$$ROOT")`, `group_by(k="$$ROOT")`), with a hint to write it without the dollar or use `agg.Op(...)` for a server variable.

The same check covers the `sort` and `partition_by` of a window (`.over(sort="placedd")`) and the field names of a filter written as a dictionary (`filter({"statuss": "paid"})`, also inside `$and`, `$or` and `$nor`). In a filter dictionary only the first part of a dotted key is checked against the columns; the rest of a dotted key is not checked, in a nested object or below a link. A field of the model passed as an object is checked by the model as before. The text input of an accumulator or of a function is checked too: `agg.Sum("totl")` in a `group_by().agg()` and `agg.Upper("statuss")` in `with_columns` raise `QueryError` with a hint. Before, they built, and the answer was 0 or an empty text.

A step reads the columns as they were before it. A column that the same step makes is not there yet, so `with_columns(a=agg.Col("x"), b=agg.Upper("a"))` raises, and the message says to make `a` in one step and use it in the next. That holds for `select` and for the windows of the same `with_columns` as well.

Where a function takes a value, a text is a text and is not checked: `agg.Concat("hello", "-", "world")`. To read a second field there, give it as a model field or `agg.Col("name")`. `agg.Lit("$text")` and `agg.Op(...)` with text arguments are data too.

The plain arguments of a function are text or numbers, never fields: `chars` of `agg.Strip`, `timezone` and `format` of the date functions take text, and `start`, `length`, `every`, `digits` and `index` take a whole number (an `int`, not a `bool`). Another type raises `QueryError` with a hint. A text that starts with `$` there is text, not a field of the document:

```python
# trims the characters $, s, e, c, r and t at both ends; the field "secret" is not read
Item.find().frame().select(out=agg.Strip("name", chars="$secret"))
```

The first argument of a function is a field, a path as text or an expression. A dict or a list with an operator in it (`{"$toUpper": "$secret"}`, `{"$function": ...}`) is refused with `OperatorValueError`; build the expression with the functions of `agg`, or with `agg.Op`.

Three expressions in `beanie.agg` work over a field, and each takes everything
it needs as arguments (no chains):

```python
from beanie import agg

await (
    Order.find()
    .frame()
    .with_columns(lines=agg.Size(Order.items))  # items in the order
    .filter(agg.Size(Order.items) > 1)  # compare in a filter
    .group_by(Order.customer.country)
    .agg(
        gold=agg.Sum(agg.When(Order.customer.tier == "gold", 1, 0)),
        units=agg.Sum(
            agg.ArraySum(Order.items.qty)
        ),  # sum over the elements
    )
    .to_list()
)
```

- `agg.Size(field)`: the number of elements of an array.
- `agg.ArraySum(path)`: the sum of a field over the elements of an array.
- `agg.When(condition, then, otherwise=None)`: one call. The condition is a
  comparison (`Order.customer.tier == "gold"`, `agg.Size(Order.items) > 2`) or
  a filter written like the one of `find()`; it is inside the call, so the
  levels of the logic stay visible.

Expressions can be compared with `> >= < <= == !=` and nest inside each other
and inside accumulators.

## Analysis: buckets, pivot, windows, statistics

```python
# counting and the most common values
Order.find().frame().top(Order.status, n=5)  # value and how often
Order.find().frame().filter({"paid": True}).count(
    "n"
)  # one row with the number

# time series and ranges (output column is named "bucket" by default)
Order.find().frame().time_bucket(Order.placed, "month").agg(
    revenue=agg.Sum(Order.total)
).sort("bucket")
Order.find().frame().bucket(Order.total, boundaries=[0, 10, 100]).agg()

# a table of one value against another
Order.find().frame().pivot(
    index=Order.plan, on=Order.country, value=agg.Sum(Order.total)
)

# columns computed over a window of rows, without removing rows
Order.find().frame().with_columns(
    running=agg.Sum(Order.total).over(sort=Order.placed, window="running"),
    place=agg.Rank().over(partition_by=Order.country, sort="-total"),
    before=agg.Shift(Order.total, -1, default=0).over(sort=Order.placed),
    smooth=agg.ExpMovingAvg(Order.total, alpha=0.3).over(sort=Order.placed),
)

# several summaries in one pass
Order.find().frame().facet(
    total=lambda f: f.count("n"),
    plans=lambda f: f.top(Order.plan, n=3),
)
```

- Each `facet` branch is a function of a Frame that returns the Frame (a
  `group_by` needs its `.agg(...)` before it is returned).
- `count(name="count")` always gives one row. With no rows the row is
  `{"count": 0}`, so `rows[0]["count"]` is safe (it needs MongoDB 6.0).
  Inside a `facet` branch it is a plain `$count` and no rows give an empty
  list, because MongoDB refuses `$unionWith` there.
- `time_bucket(field, unit, every=, as_="bucket", timezone=, by=)` names its
  output column `"bucket"` by default (pass `as_="month"` to rename it, and
  sort or reference it by that name instead of the input field; `by` is one
  field or a list of fields, and no key may be named like `as_`).
  `bucket(field, boundaries=... or auto=...)` returns a group too; finish
  either with `.agg(...)`, and with no accumulators they count.
- A window by value, not by rows: `window=agg.Range(-7, 0, unit="day")` takes
  the rows whose date is at most 7 days before this one, `agg.Range(-10, 10)`
  the rows whose number is within 10. `agg.Rows(-2, 0)` is the same as the
  pair `(-2, 0)` (rows). `"current"` and `"unbounded"` work as bounds in both.
  `unit` is year, quarter, month, week, day, hour, minute, second or
  millisecond; leave it out for numbers. A `Range` window needs exactly one
  `sort` field holding numbers or dates (MongoDB refuses an `_id`).
  For example a 7 day average:
  `agg.Avg("total").over(sort=Order.placed, window=agg.Range(-7, 0, unit="day"))`.
- `.over(partition_by=, sort=, window=)` is there for `Sum`, `Avg`, `Min`,
  `Max`, `Count`, `Std`, `StdPop`, `First`, `Last`, `Push`, `AddToSet`,
  `Median` (only `approximate=True`) and `Quantile`. A rolling count of orders in 7 days:
  `agg.Count().over(sort=Order.placed, window=agg.Range(-7, 0, unit="day"))`.
  `First` and `Last` need a `sort` in any case. `Median(approximate=True)` and
  `Quantile` need MongoDB 7.0 (6.0 refuses them in a window), and `Quantile`
  gives a list in a window. The exact `Median` has no window form, MongoDB has
  no exact median in a window: it raises `QueryError` and names
  `approximate=True`. `CountDistinct` has no window form, MongoDB cannot count distinct
  values in a window; take `agg.Size` of a column made with
  `AddToSet(field).over(...)`.
- A window is `window="running"`, `"all"`, a number of rows (this one and the
  ones before it) or a pair like `(-2, 0)`. `Rank`, `DenseRank`, `RowNumber`
  `Shift` and `ExpMovingAvg` need a `sort`, and so do a running, a last-n and a pair window.
  `"all"` (or no `window`) takes the whole partition and needs no `sort`, for
  example a share of the total:
  `.with_columns(all=agg.Sum("revenue").over(window="all"))`.
  `Rank`, `DenseRank` and `RowNumber` take exactly one sort field, because
  MongoDB ranks by one sort key: two fields (`sort=("-n", "product")`) raise
  `QueryError` where the window is written with the hint "Use one sort key" (a
  tie-break key is not supported in 3.0). `Shift`, `ExpMovingAvg` and the
  running windows accept several.
- A window value may be a part of an expression, of a comparison or of a
  function call, in `with_columns`, `select` and `filter`: the share of the
  total is `agg.Col("revenue") / agg.Sum("revenue").over(window="all")`. The
  window may also come first: `agg.Max("price").over(partition_by="category") > 25`
  keeps the groups where some price is above 25.
  Frame puts each window in a temporary column (named `__window_1` and so on)
  before the step, computes the step, and removes the column, so the result
  has no extra column. The same window written twice is computed once, and
  `get_aggregation_pipeline()` and `explain()` show the extra stages. A window
  inside another window, and a window in a step that has no place for one
  (`fill_null`, the accumulators of `group_by`), raise `QueryError`.
- `agg.ExpMovingAvg(field, alpha=0.3)` (or `n=10` periods, `alpha` is then
  `2 / (n + 1)`) is the exponential moving average: newer values weigh more.
  It takes no `window`, it runs from the first row of the partition in the
  order of `sort` (`ewm_mean` of Polars, `$expMovingAvg`).
- `agg.Cov(x, y)` and `agg.CovPop(x, y)` are the sample and population
  covariance of two fields, `agg.Corr(x, y)` is their correlation. Only the
  rows where both are numbers count. `Cov` and `CovPop` work in `group_by`
  and in a window; `Corr` only in `group_by` (a window has no correlation
  operator: divide `Cov` by the two `Std` columns). See the recipe
  [Do two columns move together](recipes.md#do-two-columns-move-together)
  for the precision limits.
- Statistics: `agg.Std`, `agg.StdPop`, `agg.CountDistinct`, `agg.Median` and
  `agg.Quantile(field, 0.9)` (a number or a list). `Median` is exact, as in
  pandas and Polars (47, 48, 49, 50 give 48.5): the group holds all its values
  in memory while it is made, so a group whose values do not fit in 16 MB
  fails; `agg.Median(field, approximate=True)` is the `$median` of MongoDB
  (t-digest, it answers one of the values) for very large groups. `Quantile`
  and the approximate median need MongoDB 7.0 and are approximate. The exact
  median of Decimal128 values is a Decimal128, the approximate one is a double.
  A NaN sorts first in MongoDB and is not skipped: values nan, 1, 2 give 1.0,
  where pandas skips the NaN and gives 1.5.
- `drop(*fields)` removes fields, `explode(field, keep_empty=, index=)` takes
  options.
- `sample(n)` returns a random sample, so the answer is inexact.

## Names of group keys

A group key given as a path is named by the last segment of the path: `group_by("items.sku")` gives the column `sku`. Name a key yourself with a keyword, `group_by(item="items.sku")`, and the column is `item`. Two keys that would get the same name, for example `group_by("items.sku", sku="region")`, raise a `QueryError` ("two keys would be named 'sku'; name one of them"). See [Group by](group.md#group-by-several-fields).
