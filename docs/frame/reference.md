# Frame reference

## Methods

| Method | Pipeline stage | Notes |
|---|---|---|
| `filter(*conditions)` | `$match` | Same conditions as `find()`: a dictionary, an operator, a comparison of fields, or an `agg` expression. A dictionary is checked for the operators that run JavaScript (`$where`, `$function`, `$accumulator`) at any depth, as `raw_stage` is. Consecutive filters become one `$match`. |
| `select(*fields, **named)` | `$project` | Keeps the named fields and computes any `named` columns. `_id` stays. |
| `drop(*fields)` | `$unset` | Drops the named fields from each row. |
| `with_columns(**fields)` | `$set` | Values: plain value, model field, arithmetic expression, or an `agg` expression (`agg.Concat`, `agg.Upper`, `agg.Op`, etc.). |
| `group_by(*fields, **named).agg(**accumulators)` | `$group` and `$project` | One row per group. See [Group](group.md). |
| `count(name="count")` | `$count` | Counts rows into one document `{name: n}`. Returns a Frame (call `.value()` for the integer). |
| `top(*fields, n=10, as_="count", **named)` | `$group`, `$sort`, `$limit` | Top `n` most frequent values of the field(s) with their counts. |
| `time_bucket(field, unit, *, every=None, as_="bucket", timezone="UTC", by=())` | `$group` with `$dateTrunc` | Groups rows into fixed time buckets; chain `.agg(...)` to compute per-bucket totals. See [Time series](series.md). |
| `bucket(field, *, boundaries=None, auto=None, default=None)` | `$bucket` / `$bucketAuto` | Groups rows into numeric or date ranges; chain `.agg(...)` to compute per-bucket totals. See [Analysis](analysis.md). |
| `pivot(*, index, on, value=None)` | `$group`, `$replaceWith` | Turns distinct values of `on` into columns (`value` is an accumulator, defaulting to a count). See [Analysis](analysis.md). |
| `facet(**branches)` | `$facet` | Runs multiple named Frame sub-pipelines over the same input rows in one query. |
| `sort(*args, merge=False)` | `$sort` | Strings, model fields, `(field, SortDirection)` tuples. At least one key; anything else raises `QueryError`. `merge=True` appends keys to the last sort and replaces duplicates. |
| `clear_sort()` | | Removes the last sort step when the last step is a sort. See [Columns](columns.md#one-sort-clear_sort-and-merge). |
| `limit(n)`, `head(n)` | `$limit` | `head` is another name for `limit`. |
| `tail(n)` | `$sort`, `$limit`, `$sort` | The last n rows of the sorted result, in the order of the sort. Needs a `sort` that no later step has lost, see [Columns](columns.md#tail). |
| `skip(n)` | `$skip` | |
| `sample(n)` | `$sample` | `n` random rows. |
| `explode(field, *, keep_empty=False, index=None)` | `$unwind` | One row for each list element. See [Join](join.md#explode). |
| `lookup(other, left_on=, right_on=, as_=, with_deleted=)` | `$lookup` | Matches stay as a list. A model with soft delete adds only the rows that are not deleted, `with_deleted=True` adds all. |
| `join(other, left_on=, right_on=, how=, as_=, with_deleted=)` | `$lookup` and `$unwind` | One row per match, the match is a nested object under `as_`. `how` is `"left"` or `"inner"`. A model with soft delete adds only the rows that are not deleted, `with_deleted=True` adds all. |
| `rename(old="new")` | `$set`, `$unset` | See [Columns](columns.md#rename-drop_nulls-and-fill_null). |
| `fill_null(field=value)`, `drop_nulls(*fields)` | `$set`, `$match` | See [Columns](columns.md#rename-drop_nulls-and-fill_null). |
| `forward_fill(*fields, sort=, partition_by=)`, `backward_fill(...)` | `$fill` | Last (or next) known value in a gap of an ordered series. See [Columns](columns.md#forward_fill-and-backward_fill). |
| `densify(field, step=, unit=, partition_by=, bounds=)` | `$densify` | Add the rows a numeric or date series lacks. See [Columns](columns.md#densify). |
| `unique(*fields, keep=)`, `distinct` | `$group`, `$replaceWith` | One whole row for each distinct combination. See [Reshape](reshape.md). |
| `concat(other, with_deleted=)`, `union` | `$unionWith` | Rows of another model, collection or Frame. A model with soft delete adds only the rows that are not deleted. See [Reshape](reshape.md). |
| `unpivot(on, index=(), variable_name="variable", value_name="value")` | `$set`, `$unwind`, `$project` | Columns to rows. See [Reshape](reshape.md). |
| `describe(*fields, median=False)` | `$group` and others | One row of statistics for each field. See [Reshape](reshape.md). |
| `raw_stage(stage)` | as given | Any stage as a dictionary. |
| `set_session(session)` | | Returns a new Frame bound to the given MongoDB client session. |
| `to_list(length=None)` | | Run and return the rows. |
| `value()` | | The one value of a one-row, one-column result. See [Frame](index.md#one-value). |
| `explain(verbosity=)` | `explain` | MongoDB's plan for the pipeline. See [Frame](index.md#explain). |
| `to_pandas()`, `to_polars()`, `to_arrow()` | | Run and return a table. Optional extras, see [Frame](index.md#pandas-polars-and-arrow). |
| `columns` | | The names of the result columns in the order of the result, or `None` when they depend on the data. See [Frame](index.md#columns). |
| `get_aggregation_pipeline()` | | The stages as a list. A `pivot` in them is checked when the stages run through Beanie (`to_list()`, `to_aggregation_query()`, `explain("executionStats")`, a saved or code query of the data service); stages that you send yourself with the driver are not checked. |
| `to_aggregation_query()` | | The same pipeline as an [aggregate](../odm/aggregate.md) query. |

## Raw stages

`raw_stage()` adds one pipeline stage exactly as you write it: a dictionary with one key that starts with `$`. Use it for what Frame has no method for, such as `$graphLookup`. Random sampling, `$unionWith`, `$fill` and `$densify` already have methods: `sample`, `concat`, `forward_fill` and `backward_fill`, `densify`.

```python
rows = await (
    Product.find().frame()
    .sample(2)
    .select("name")
    .to_list()
)
```

For a stage that has no Frame method, pass it to `raw_stage()`:

```python
rows = await (
    Product.find().frame()
    .raw_stage(
        {
            "$graphLookup": {
                "from": "categories",
                "startWith": "$category",
                "connectFromField": "parent",
                "connectToField": "name",
                "as": "ancestors",
            }
        }
    )
    .select("name", "ancestors")
    .to_list()
)
```

Stages go to the database in the order you chain them. A `raw_stage()` ends the current filter, so a `filter()` after it starts a new `$match`.

A Frame reads data, so `raw_stage()` refuses a stage that writes it (`$out`, `$merge`) and any JavaScript (`$function`, `$accumulator`, `$where`), also inside a sub-pipeline of `$lookup`, `$unionWith` or `$facet`. It raises `QueryError` with a hint:

```python
Product.find().frame().raw_stage({"$out": "copy"})
# QueryError: $out writes data and is not allowed in raw_stage; use aggregate() for it
```

Use [aggregate()](../odm/aggregate.md) when you need to write the result of a pipeline.

## From find to Frame

`Product.find(conditions).frame()` carries over everything the find query holds: the `fetch_links` lookups first, then the conditions, then the sort, skip and limit. The steps you chain after `frame()` run on those rows:

```python
await (
    Product.find(Product.qty > 0)
    .sort("-price")
    .limit(3)
    .frame()
    .select("name", "price")
    .to_list()
)
# the three most expensive products in stock, with two fields
```

The limit of the find query comes before the steps that follow it, as in the order you write. To sort after a `group_by()`, chain the `sort()` after it.

## Limits

- A Frame starts from a find query (`Product.find().frame()`) or from the model (`Frame(Product)`, with `from beanie.queries import Frame`). There is no `Product.frame()`.
- You cannot iterate a Frame with `async for`. Use `to_list()`.
- Rows are dictionaries unless you pass `projection_model` to `frame()`.
