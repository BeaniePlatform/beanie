# Group

`group_by()` puts rows with the same value in one group. It gives a `FrameGroupBy` (`beanie.queries.FrameGroupBy`), and `bucket()` gives a `FrameBucketBy` (`beanie.queries.FrameBucketBy`); both have one method, `agg()`, which gives the Frame back. `agg()` computes one value for each group, such as a total or a count. The result has one row per group. The key columns come first, in the order you gave them, then the results in the order of the keywords of `agg()`.

```python
from beanie import agg

rows = await (
    Product.find()
    .frame()
    .group_by(Product.category)
    .agg(
        total=agg.Sum(Product.price),
        n=agg.Count(),
        avg=agg.Avg(Product.price),
        lowest=agg.Min(Product.price),
        highest=agg.Max(Product.price),
    )
    .sort("category")
    .to_list()
)
# [{"category": "choc",  "total": 8.0,  "n": 2, "avg": 4.0,  "lowest": 3.0,  "highest": 5.0},
#  {"category": "drink", "total": 2.0,  "n": 1, "avg": 2.0,  "lowest": 2.0,  "highest": 2.0},
#  {"category": "meat",  "total": 40.0, "n": 2, "avg": 20.0, "lowest": 15.0, "highest": 25.0}]
```

Each keyword of `agg()` becomes a field of the result. The group field keeps its own name (`category` here). Other fields of the original rows are not in the result.

## Group by several fields

A key can be an expression. Give it a name with a keyword:

```python
rows = await (
    Order.find().frame()
    .group_by(year=agg.Year(Order.placed), country=Order.customer.country)
    .agg(n=agg.Count())
    .to_list()
)
# [{"year": 2025, "country": "DE", "n": 12}, ...]
```

See [functions](columns.md#functions) for the expressions you can use.

Give several fields to `group_by()`. A group is a combination of their values.

```python
await (
    Product.find()
    .frame()
    .group_by("category", "qty")
    .agg(n=agg.Count())
    .sort("-qty", "category")
    .limit(3)
    .to_list()
)
# [{"category": "drink", "qty": 50, "n": 1}, {"category": "choc", "qty": 10, "n": 1}, ...]
```

A key given as a field is named by the last segment of its path
(`Order.items.sku` gives the column `sku`, `Order.customer.country` gives
`country`). Name a key yourself with a keyword, `group_by(item=Order.items.sku)`.
Two keys that would get the same name raise a `QueryError` (it is also a `ValueError`): name one of them.

## Accumulators

The accumulators are in the module `beanie.agg`.

| Accumulator | Result for each group |
|---|---|
| `agg.Count()` | The number of rows. Takes no field. |
| `agg.Sum(field)` | The sum of the field. |
| `agg.Avg(field)` | The average. |
| `agg.Min(field)` | The smallest value. |
| `agg.Max(field)` | The largest value. |
| `agg.First(field)` | The value in the first row of the group. |
| `agg.Last(field)` | The value in the last row of the group. |
| `agg.Push(field)` | A list with the value of every row. |
| `agg.AddToSet(field)` | A list with each different value once. |

`field` is a model field or a name as a string.

For statistical accumulators (`Std`, `StdPop`, `CountDistinct`, `Median`, `Quantile`, `Cov`, `CovPop`, `Corr`), see [Analysis](analysis.md).

`First` and `Last` depend on the order of the rows. Sort before you group:

```python
await (
    Product.find().frame()
    .sort("name")
    .group_by(Product.category)
    .agg(
        first=agg.First(Product.name),
        last=agg.Last(Product.name),
        names=agg.Push(Product.name),
        prices=agg.AddToSet(Product.price),
    )
    .sort("category")
    .to_list()
)
# [{"category": "choc", "first": "Milka", "last": "Tony's",
#   "names": ["Milka", "Tony's"], "prices": [3.0, 5.0]}, ...]
```

The order of the groups in the result is not defined. Add `sort()` after `agg()` when you need an order.

## After a group

Steps after `agg()` work on the groups. You can filter them and sort them:

```python
await (
    Product.find().frame()
    .group_by("category")
    .agg(total=agg.Sum("price"))
    .filter(agg.Col("total") > 10)
    .sort("-total")
    .to_list()
)
# [{"category": "meat", "total": 40.0}]
```
