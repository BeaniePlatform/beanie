# Errors and explain

A Frame checks a step when you write it, before it asks the database. A step that cannot work raises `QueryError`. It is a `BeanieError`, and also a `ValueError` and a `TypeError`, so you can catch it with any of the three.

Some problems only MongoDB can see. Those come later, when you run the Frame (`to_list()` and the others), wrapped in Beanie's `ExternalError` / `OperationFailure` driver error (with the raw server message in `__cause__`). They are at the end of this page.

Every message below is copied from a run, with these models:

```python
from typing import Annotated
class Customer(BaseModel):
    country: str
    tier: str


class Order(Document):
    status: Annotated[str, Indexed()]
    total: float
    placed: datetime.datetime
    customer: Customer
    customer_id: PydanticObjectId | None = None
```

## Names

A name written as text must be a field of the model, or a column that an earlier step made.

```python
Order.find().frame().group_by("statuss")
# QueryError: 'statuss' is not a field of the model or a column of an earlier step; did you mean 'status'?

Order.find().frame().sort(Order.customer.countri)
# QueryError: Order.customer.countri: no field 'countri' in Customer, did you mean 'country'?
```

Fix the spelling. The hint is the closest name.

The Python name of a field that is stored under an alias, and the text `id`, are not columns of a result: the rows have the stored name (`fn` for `full`, `_id` for `id`). Every step that takes a name refuses them with the same message and a hint with the stored name:

```python
Product.find().frame().select("full")
# QueryError: 'full' is not a column of the result, the field is stored as 'fn'; write the model field or 'fn'

Product.find().frame().select(
    Product.full
)  # works: the model field is understood
Product.find().frame().select("fn")  # works: the stored name
```

This is the rule of `select`, `group_by`, `filter` (the keys of a dictionary), `sort`, `drop`, `rename`, `top`, `describe`, `unique`, `explode`, `join` and the fields an accumulator or a function reads. A column that an earlier step made keeps its own name, also when it is the same as the name of a field. A model that has child models (the parent of the family) follows the same rule: its own `id` and aliased names are refused, and the fields of its children are accepted. The dictionary of `find({"full": 1}).frame()` is read by the Frame, so its keys follow this rule too; a `find()` query that stays a query does not check its dictionary (see [Finding documents](../odm/find.md)).

The check also covers the `sort` and `partition_by` of a window, the keys of a filter written as a dictionary (`filter({"tickr": "A"})`) and the field an accumulator or a function reads (`agg.Sum("totl")`, `agg.Upper("statuss")`).

A logical operator of a filter dictionary takes a list of dictionaries. `$and`, `$or` and `$nor` with another value, or with a part that is not a dictionary, are refused when you write the filter, and `agg.Concat` refuses a part that is a list or a dictionary (give each part as its own argument):

```python
Order.find().frame().filter({"$and": {"status": "paid"}})
# QueryError: $and takes a list of filters, got dict

Order.find().frame().filter({"$or": [{"status": "paid"}, 3]})
# QueryError: every part of $or is a filter (a dictionary), got int

agg.Concat("status", ["a", "b"])
# QueryError: a part of Concat is a text, a model field or an expression, got list
```

A column that a step makes can only be used by the next step:

```python
Order.find().frame().with_columns(a=agg.Col("total"), b=agg.Upper("a"))
# QueryError: 'a' is made by this same step, so it is not there yet. Make it in one step and use it in the next.
```

The check is off when the columns are not known: after `pivot`, `concat` or `raw_stage`, and for a model with `extra="allow"`. A wrong name then is not an error, it gives an empty column.

### Input of the wrong kind

A step checks what it is given when you call it, and raises `QueryError` with a hint:

- `filter` takes a dictionary, a Beanie operator or a comparison of fields (`Order.total > 5`), or an `agg` expression. A bool (the result of comparing two plain values), a text such as `"total > 5"` or a number is refused, and so is a dictionary whose key is not text.
- `facet` takes one function for each branch. The function gets a Frame and must return a Frame: a branch that stops at `group_by(...)` or `bucket(...)` without `.agg(...)`, or that returns nothing, is refused.
- `raw_stage` takes one stage: a dictionary with one key, and the key starts with `$`. Use one call for each stage.
- `tail` turns the sort over, so the sort must be by fields with a direction. After a sort by a value such as `{"$meta": "textScore"}`, sort again by a field before `tail`.

### A text that is a name

In `select`, `with_columns` and `fill_null` a keyword value that is plain text is a value. A text that names a field is most likely a mistake, so it is refused:

```python
Order.find().frame().with_columns(label="status")
# QueryError: 'status' is a field of the model, and a plain text is a value here.
# To read the field use agg.Col('status') or the model attribute, to write the text use agg.Lit('status').
```

| You mean | Write |
|---|---|
| The value of the field | `with_columns(label=Order.status)` or `agg.Col("status")` |
| The word "status" | `with_columns(label=agg.Lit("status"))` |

See [Columns](columns.md#text-is-a-value).

## Group keys

```python
Order.find().frame().group_by(agg.Year(Order.placed))
# QueryError: a key that is an expression needs a name, for example group_by(year=agg.Year(Order.placed))

Order.find().frame().group_by(
    "customer.country", Order.status, status=Order.status
)
# QueryError: two keys would be named 'status'; name one of them, for example group_by(status_2=...)
```

A key made by an expression has no field name, so you give it one with a keyword. A key given as a field is named by the last part of its path, so two keys can end up with the same name: name one of them.

## Steps that need arguments

| Call | Message |
|---|---|
| `drop_nulls()` | `drop_nulls needs at least one field` |
| `bucket(Order.total)` | `bucket needs boundaries or auto` |
| `pivot(index="status", on="status", ...)` | `index and on must be different fields` |
| `join(..., how="outer")` | `how must be 'inner' or 'left', got 'outer'` |
| `pivot(...)` whose values of `on` give one column name twice (`1` and `"1"`, a missing value and null) | `pivot: the values of `on` must give different column names ...` (a `MalformedQueryError`, raised before the rows are read) |

Some names and options that would silently do nothing, or replace something, are refused too:

| Call | Why |
|---|---|
| `group_by("status").agg(_id=Count())` | `_id` is the key of the group, give the accumulator another name |
| `bucket(Order.total, auto=3, default="x")` | `default` is for `boundaries`; `auto` puts every row in a range |
| `explode("tags", index="")` | `index` must be a column name |
| `join(Customer, left_on=..., as_="status")` (also `lookup`) | `as_` would replace the column `status` |
| `concat(other_frame, with_deleted=True)` | `with_deleted` is for a model; a Frame brings its own filters |
| `filter({"price": {"$gt": window}})` with a window value | a window value in a dictionary filter must be inside `$expr`, at the top level or inside `$and`, `$or`, `$nor` (or write `Model.price > window`) |
| `unpivot(5)`, `unpivot("price", index=None)`, `time_bucket(..., by=None)`, `densify(..., partition_by=5)` | a field list is a field name, a field, or a list or tuple of them |
| `Frame(Sale).select(Refund.title)`, or `Refund.amount` in any step that takes a field | the field belongs to `Refund`, and this Frame reads `Sale`: bring `Refund` in with `join`, `lookup` or `concat` first, or write the column as text |

A field of a model is accepted when its model is the Frame's own (a parent or a child class counts as the same family), or was brought in by class with `join`, `lookup`, `concat` or `union`. The check is made on the fields you pass to a step, and on the fields inside an expression (`B.n + 1`, `agg.When(...)`, `agg.Size(...)`), an accumulator, a window (`.over(...)` with its `partition_by` and `sort`) or a group key. A field written as text (`agg.Col("n")`, `"n"`) has no model and is not checked. A model reached only through `raw_stage` is not known to the Frame, so use text names for its columns there.

In `select(x={...})` or `select(x=[...])` a dict or list that holds no field or expression is a value: the column `x` holds it as it is (it is not read as a nested projection).

`select`, `sort`, `drop`, `rename`, `fill_null`, `top`, `describe` and `unpivot` raise a message of the same kind (`... needs at least one field`) when you call them with nothing to work on.

## Windows

```python
agg.Sum(Order.total).over(window="running")
# QueryError: this window needs a sort: a running, last n rows, Rows or Range window, a rank,
# a row number and a shift need one; a window over all rows ("all", or no window) does not
```

Add `sort=`. The other window errors:

| Call | Message and what to do |
|---|---|
| `over(sort="placed", window="all-time")` | `window is "running", "all", a number of rows, a pair like (-2, 0), agg.Rows(-2, 0) or agg.Range(-7, 0, unit="day")`. Pick one of those. |
| `over(sort=["placed", "total"], window=agg.Range(-1, 0))` | `a Range window needs one sort field (a number or a date), not 2`. Sort by one field, or use `agg.Rows`. |
| `agg.CountDistinct(...).over(...)` | `CountDistinct has no window form, MongoDB cannot count distinct values in a window. Take the size of the distinct values instead: agg.Size over a column made with AddToSet(field).over(...)`. |

### A window inside another window, or in a step with no place for one

A window may be a part of an expression or a function in `with_columns`, `select` and `filter` (the [recipe](recipes.md#the-share-of-each-order-in-the-total) shows the share of a total in one step). Two places refuse it, and `fill_null` refuses it when you write the call, like every other step:

```python
Frame(Order).with_columns(
    x=agg.Sum(Order.total / agg.Sum(Order.total).over(window="all")).over(
        partition_by="customer"
    )
)
# QueryError: a window value (.over(...)) cannot be inside another window. Make a column with the inner one first: ...

agg.Sum(agg.Sum(Order.total).over(window="all"))
# QueryError: a window value (.over(...)) cannot be the input of an accumulator, a shift, a size or another window. Make a column with it first: ...

Frame(Order).fill_null(total=agg.Avg(Order.total).over(window="all"))
# QueryError: a window value (.over(...)) cannot be used in this step. Make a column with it first: ...
```

Make a column with the window in `with_columns`, then use `agg.Col(...)` in the step.

## Fills and series

| Call | Message |
|---|---|
| `forward_fill("total", sort=[])` | `forward_fill needs a sort, for example sort='day'` |
| `densify("placed", step=0, unit="day")` | `step must be a number above 0, got 0` |
| `densify("placed", step=1, unit="days")` | `unit must be one of year, quarter, month, week, day, hour, minute, second, millisecond, got 'days'` |
| `densify("placed", step=1)` on a `datetime` field | `'placed' is a date field, densify needs a unit` |
| `densify("total", step=1, unit="day")` on a number field | `'total' is a number field, a unit is only for dates` |
| `densify("placed", step=1, unit="day", bounds="partition")` | `bounds='partition' needs partition_by, or use bounds='full'` |
| `agg.ExpMovingAvg("total", alpha=2)` | `alpha is a number above 0 and below 1, got 2` |
| `agg.ExpMovingAvg("total", alpha=0.5, n=3)` | `ExpMovingAvg takes alpha (0 to 1, not including) or n (a number of periods), one of them` |

Leaving out `sort` altogether is Python's own `TypeError`: it is a required keyword.

## Your own operators

`agg.Op` is the way to write an operator that `beanie.agg` does not have.

```python
agg.Op("toUpper", "x")
# QueryError: an operator is written like '$toUpper', got 'toUpper'

agg.Op("$function", {})
# QueryError: $function runs JavaScript on the server and is not allowed
```

`$function`, `$accumulator` and `$where` run JavaScript and are refused.

## value() and explain()

```python
await (
    Order.find()
    .frame()
    .filter(Order.status == "zzz")
    .select("total")
    .value()
)
# QueryError: value() needs one row, got none

await Order.find().frame().select("total").value()
# QueryError: value() needs one row, got more than one

await Order.find().frame().select("total", "status").limit(1).value()
# QueryError: value() needs one column, got status, total

await Order.find().frame().explain(verbosity="loud")
# QueryError: verbosity is one of queryPlanner, executionStats, allPlansExecution, got 'loud'
```

`value()` is for a result of one row and one column, like a count or a total. Select the one column, or group to one row.

## A missing library

`to_pandas()`, `to_polars()` and `to_arrow()` need their library. Without it you get `MissingDependencyError` (an `ImportError`):

```
MissingDependencyError: the package pandas is not installed: pip install 'beanie[pandas]'
```

## Errors from MongoDB

Some limits are in the server. Frame does not check them, and MongoDB refuses the pipeline when you run the Frame. Beanie wraps the driver error in an `ExternalError` subclass that is also catchable as `pymongo.errors.OperationFailure`, with short text `operation failed (code ...)` and the raw server message in `__cause__`:

```python
Order.find().frame().with_columns(
    n=agg.Sum("total").over(sort="_id", window=agg.Range(-1, 0))
)
# OperationFailure: operation failed (code 5429414)
#   __cause__: Invalid range: Expected the sortBy field to be a number, but it was objectId
```

A window by value (`Range`) needs a number or a date, and an `ObjectId` is neither. Sort by `placed`, or use `agg.Rows`.

```python
Order.find().frame().with_columns(
    m=agg.Median("total", approximate=True).over(
        sort="placed", window="running"
    )
)
# on MongoDB 6.0: OperationFailure: operation failed (code ...)
#   __cause__: Unrecognized window function, $median
```

`Median(approximate=True)` and `Quantile` need MongoDB 7.0, in a window and in a group alike (the exact `Median` in a group does not; in a window it is a `QueryError`). In a group on 6.0 the message is `unknown group operator '$median'` (`'$percentile'` for `Quantile`).

## Reading explain()

`explain()` asks MongoDB how it would run the pipeline, and returns the answer as a dictionary. What you want to know is whether an index is used. Look at the plan of the `$cursor` stage:

```python
plan = await (
    Order.find().frame()
    .filter(Order.status == "paid")
    .group_by("status")
    .agg(n=agg.Count())
    .explain()
)
# the plan of the first stage:
#   GROUP
#     PROJECTION_COVERED
#       IXSCAN (status_1)       <- the index on status is used
```

The same pipeline with a filter on a field that has no index:

```python
Order.find().frame().filter(Order.total > 150).group_by("status").agg(
    n=agg.Count()
).explain()
#   GROUP
#     COLLSCAN                  <- every document is read
```

| In the plan | Meaning |
|---|---|
| `IXSCAN (name)` | An index is used. |
| `COLLSCAN` | The whole collection is read. Fine for small ones. For big ones add an index on the filtered field. |
| `PROJECTION_COVERED` | The answer comes from the index alone, no document is read. |

A filter at the start of the pipeline can use an index. A `filter` after a `group_by` runs on the groups, as a `$match` stage, and the first stage still reads everything:

```python
Order.find().frame().group_by("status").agg(n=agg.Count()).filter(
    {"n": {"$gt": 1}}
).explain()
# stages: $cursor, $match, $project     the cursor reads the collection with COLLSCAN
```

The list of stages differs between servers. On 8.0 the grouping is part of the `$cursor` stage (`GROUP` in its plan), on 6.0 it is a stage of its own (`$cursor`, `$group`, `$project`). `IXSCAN` and `COLLSCAN` are the same on both.

### How much was read

`explain(verbosity="executionStats")` runs the pipeline and counts. For the same two pipelines on 200 orders:

| | keys examined | documents examined |
|---|---|---|
| filter on `status` (indexed) | 20 | 0 |
| filter on `total` (no index) | 0 | 200 |

The numbers are in the `executionStats` of the `$cursor` stage. A big number of documents examined next to a small result is the sign that an index is missing.
