# Aggregation

Aggregation computes values from many documents: totals, averages, groups. Beanie gives you short methods for simple cases and a way to run any MongoDB aggregation pipeline.

The examples use this model:

```python
from beanie import Document


class Product(Document):
    name: str
    category: str
    price: float
```

## Sum, average, minimum, maximum

These methods work on one field. Call them on the class to use all documents, or on a find query to use only the matches.

```python
total = await Product.sum(Product.price)
average = await Product.avg(Product.price)
cheapest = await Product.min(Product.price)
dearest = await Product.max(Product.price)

# Only chocolate
chocolate = Product.find(Product.category == "chocolate")
chocolate_total = await chocolate.sum(Product.price)
```

If no document matches, `sum()`, `avg()`, `min()` and `max()` return `None`. A document that lacks the field is left out. Beanie does not check the type of the field or that the name exists, and gives what the server gives: `sum()` of a text field or of an unknown name is `0`, `avg()` of either is `None`, `min()` and `max()` of a text field are the smallest and the largest text, and `min()` and `max()` of an unknown name are `None`. It is not checked on purpose: Beanie checks only what it can guarantee.

`sum()`, `avg()`, `min()` and `max()` also take an expression: `Product.sum(Product.price * 2)`. A number raises `QueryError` that points to `count()`, and so does anything else that is not a field, a name or an expression (`None`, a list, a dict).

On a find query, the `sort()`, `skip()` and `limit()` of the query cut the documents before `sum()`, `avg()`, `min()`, `max()` and `aggregate()` work on them, so `Product.find().sort("-price").limit(3).sum(Product.price)` adds up the three dearest products. `distinct()` ignores them. The scope of the query is the same for all of them: a soft deleted document and the documents of a child class are left out, and `with_deleted=True` or `with_children=True` on the query brings them in.

You can give the field as a name too, `Product.sum("price")`. The name is the Python name of the field, also when the database stores it under an alias, and `"id"` means the stored `_id`. If a field of the model is stored under the name `id` (`code: int = Field(alias="id")`), `"id"` is that field. A text name means the field stored under that key first, and only then the Python name of a field: for `x: int = Field(alias="y")` and `y: int = Field(alias="z")`, `sum("y")` sums `x`.

## Distinct values

`distinct()` lists the different values of a field. On the class it can take a filter. On a find query it uses the query as the filter.

```python
categories = await Product.distinct("category")
cheap_categories = await Product.find(Product.price < 10).distinct(
    "category"
)
```

It reads the same documents as `find()`. A [soft deleted](soft-delete.md) document is not in the result, and a class in a [family](inheritance.md#finding-documents-in-a-family) sees only its own documents. Pass `with_children=True` to include the children.

```python
await Vehicle.distinct(
    "color", with_children=True
)  # cars, trucks and the rest
```

For the whole collection, with deleted documents and every class, ask pymongo:

```python
await Product.get_pymongo_collection().distinct("category")
```

### The rules of the answer

The answer is the same as the `distinct` command of MongoDB gives, also when the query has `fetch_links=True` or a search stage (then the documents are read with the linked documents loaded in, and a dotted key can reach into them, for example `"owner.name"`). The order of the list is not defined: sort it yourself if you need an order.

- A dotted key goes through lists of embedded documents at every level: for `boxes` that is a list of documents with a `label`, `"boxes.label"` gives the labels of all the boxes.
- A number in the key is a position in a list: `"tags.0"` is the first tag of each document.
- A value that is a list is spread into its elements, one level. A document where the key leads nowhere adds nothing, and a field that is `None` adds `None`.
- The key is a text or a field of the model. `Product.distinct(Product.category)` is the same as `distinct("category")`, and a field with an alias gives its stored name. Any other key (`distinct(5)`, `distinct(None)`) raises `QueryError` at the call.
- The first part of the key is the name as stored in the database. The key `"id"` raises `QueryError` (the id is stored as `_id`, write `"_id"`), unless a field of the model is stored under the name `id`: then `"id"` is the stored name of that field and gives its values. The Python name of a field that has an alias raises `QueryError` too: for `full: str = Field(alias="fn")` write `"fn"`. A name that no field has gives an empty list.
- A result bigger than 16 MB without `fetch_links` is the error of the server, a limit of the command. With `fetch_links` the answer has no such limit.

## Your own pipeline

`aggregate()` takes a list of MongoDB pipeline stages. It returns a query that you can await directly (`await Product.aggregate(pipeline)`), run with `to_list()`, or iterate with `async for`. The argument is checked at the call, before anything is sent: a pipeline that is not a list of dicts (`None`, a number, a text, one stage that is not in a list, a stage that is not a dict) raises `QueryError` with a hint. A list or a tuple of stages is taken. A generator or an iterator is refused, because the pipeline is run again by every await and a generator is empty the second time.

```python
pipeline = [
    {"$group": {"_id": "$category", "total": {"$sum": "$price"}}},
]
results = await Product.aggregate(pipeline).to_list()
# [{"_id": "chocolate", "total": 8.0}, {"_id": "meat", "total": 40.0}]
```

Without a projection model you get plain dictionaries.

`$out` and `$merge` have to be the last stage of your pipeline. A `projection_model`, `sort()`, `skip()` or `limit()` on the aggregation query would add stages after them, so the query raises `QueryError` when it runs. A `$out` or `$merge` that is not the last stage of your own list is refused by the server.

The query keeps a copy of the stages you give. A change of the list or of a stage after the call does not change the query. To run a changed pipeline, call `aggregate()` again.

### Typed results

Describe the result with a Pydantic model and pass it as `projection_model`. Use `Field(alias=...)` for names that differ from the keys of the result.

```python
from pydantic import BaseModel, Field


class CategoryTotal(BaseModel):
    category: str = Field(alias="_id")
    total: float


results = await Product.aggregate(
    pipeline, projection_model=CategoryTotal
).to_list()
```

### Aggregate over a find query

You can call `aggregate()` on a find query. Beanie then builds the pipeline in this order:

1. the filter of the find query,
2. the sort, skip and limit of the find query,
3. your stages,
4. the sort, skip and limit of the aggregation query (see below).

```python
results = (
    await Product.find(Product.price > 4).aggregate(pipeline).to_list()
)
```

Only the documents with a price over 4 go into the `$group`. The sort, skip and limit that you call on the find query cut the documents, so they come before your stages:

```python
# groups only the 3 cheapest products
await Product.find().sort("price").limit(3).aggregate([group]).to_list()
```

Inside one place the order is always sort, then skip, then limit, whatever the order of your calls. A skip or a limit of 0 means not set. A field that is named twice in a sort is an error (`QueryError`), in one call or across calls.

### Cut the result of your stages

`aggregate()` returns an aggregation query. It has its own `sort()`, `skip()` and `limit()`. They work on the result of your stages, for example on groups, and come after your stages in the pipeline:

```python
# groups all the products, keeps the 3 biggest groups
top = (
    await Product.find()
    .aggregate([group])
    .sort("-total")
    .limit(3)
    .to_list()
)
```

`skip()` and `limit()` take a whole number, zero or more. A negative number, a float, a text or `True` raises `QueryError` at the call, and `0` or `None` leaves the value unset. `clear_skip()` and `clear_limit()` remove it, as `clear_sort()` removes the sort.

This sort has the same `clear_sort()` and `sort(..., merge=True)` and the same rule for a field named twice as the sort of a find query, see [Sorting, skipping and limiting](find.md#sorting-skipping-and-limiting). A sort key here must be a field of the results of your stages, and it is not checked against the model: a key that the result does not have gives an undefined order and no error, so check the names. The text `"id"` is not refused here, because it can be a field of your result, for example made by a `$project` stage that copies `_id` into `id`. Naming a result field `id` is not recommended: use `_id`, or a name that cannot be mixed up with the id of a model. Both places can be used together, each cuts at its own place.

## Source stages and `scope_stages()`

When a pipeline starts with a MongoDB first-only source stage that returns collection documents (`$geoNear`, `$search`, `$vectorSearch`), Beanie keeps that stage first and places the model's scope `$match` (soft delete and class family) and any `find()` filter immediately after it. Metadata-only and literal first-only stages (`$indexStats`, `$collStats`, `$listSearchIndexes`, `$searchMeta`, `$planCacheStats`, `$listLocalSessions`, `$listSampledQueries`, `$documents`) run without injecting a model scope `$match`.

When writing a `$lookup` or `$unionWith` sub-pipeline against another model's collection, call `scope_stages()` from `beanie.queries` to reuse the exact same scope rules:

```python
from beanie.queries import scope_stages

lookup_pipeline = scope_stages(
    Product, with_children=False, with_deleted=False
)
```

## Explain a pipeline

Call `await query.explain(verbosity=...)` on an `AggregationQuery` to inspect MongoDB's execution plan for the pipeline (including any preceding `find(...)` filter, `sort()`, `skip()`, `limit()`, `projection_model`, driver options, and `session`). `verbosity` is `"queryPlanner"` (default), `"executionStats"`, or `"allPlansExecution"`:

```python
plan = await Product.aggregate(
    [{"$match": {"price": {"$lt": 10}}}]
).explain(verbosity="executionStats")
```

## Options

| Argument | Meaning |
|---|---|
| `session` | A pymongo session. |
| `ignore_cache` | Skip the [query cache](cache.md), for `aggregate()`, `sum()`, `avg()`, `min()`, and `max()`. Passing `ignore_cache` to `distinct()` raises `QueryError` (`distinct` never uses the query cache). |
| `projection_model` | The result type, for `aggregate()`. |
| any other keyword | Passed to pymongo (for `aggregate()`, `sum()`, `avg()`, `min()`, `max()`, and `distinct()`). |

## Other ways

For a chain of steps with filter, select, group and join, see [Frame](../frame/index.md). For search over text or vectors, see [Search](atlas-search.md).
