# When to use Frame

Beanie has several ways to read data. Pick by what you want back.

| You want | Use | You get |
|---|---|---|
| Whole documents, checked by the model | [`find()`](../odm/find.md) (or `find(on_error=OnError.COLLECT)` to collect bad rows) | Document objects |
| Raw documents without model validation | `find().raw()` | Plain dictionaries |
| A pipeline you already have as dictionaries | [`aggregate()`](../odm/aggregate.md) | What the pipeline returns |
| Totals, joined rows, computed columns, series | `find().frame()` | Rows as dictionaries, or your own model |
| To plot or model the data | `find().frame()...to_pandas()`, `to_polars()`, or `to_arrow()` | A table of that library |

A small example of each:

```python
# whole documents
products = await Product.find(Product.qty > 0).to_list()

# a result that is not a document: total per category
rows = await (
    Product.find().frame()
    .group_by(Product.category)
    .agg(total=agg.Sum(Product.price))
    .to_list()
)

# the same result as a table for analysis
table = await (
    Product.find().frame()
    .group_by(Product.category)
    .agg(total=agg.Sum(Product.price))
    .to_polars()
)
```

## What Frame is

Frame is an analysis step that runs before pandas or Polars, not a DataFrame. The database computes: filters, groups, joins and windows run inside MongoDB, and only the result comes back. So a Frame over a million documents that ends in `group_by().agg()` brings back a few rows.

What that means for you:

- Use Frame to cut the data down, then hand the small result to pandas or Polars. Do not pull every document into a table to filter it there.
- A Frame does not hold rows. Nothing runs until `to_list()`, `value()`, `to_pandas()` and the like.
- The names of the steps follow Polars (`group_by`, `with_columns`, `unique`), but only the ones MongoDB can do. A step that has no pipeline stage is not there.
- Rows are dictionaries. Pass `projection_model=` to get objects of your model.

Use `find()` when you want documents: it checks them with the model, and you can change and save them. A Frame row is a result, it is not tied to a document.

## null and a missing field

MongoDB keeps two different things: a field that is `None`, and a field that is not in the document. Python models hide the difference, because both read as `None`. Frame lets you see it, so here is how each step treats them. Take three documents:

```python
# {"name": "a", "coupon": None}      the field is null
# {"name": "b"}                      the field is missing
# {"name": "c", "coupon": "X"}
```

| Step | null and missing |
|---|---|
| `to_list()` | Different: the null row has `"coupon": None`, the missing row has no `coupon` key. |
| `to_pandas()`, `to_polars()`, `to_arrow()` | The same: both are null, and every row has the column. |
| `count()` | Counts both: 3 rows. |
| `filter({"coupon": None})` | Matches both: a and b. Use `{"coupon": {"$exists": False}}` to find only the missing one (b). |
| `filter(Product.price < 5)` and other comparisons | Match neither. |
| `drop_nulls("coupon")` | Drops both: only c is left. |
| `fill_null(coupon="none")` | Fills both. |
| `agg.IsNull("coupon")` | True for both. |
| `group_by("coupon")` | One group for both (`coupon` is `None`, 2 rows). |
| `sort("coupon")` | Both come before any value, and a null is not told from a missing field. |
| `unique("coupon")` | One row for both. |
| `agg.Sum`, `agg.Avg`, `agg.Min`, `agg.Max` | Skip both. |
| `agg.Count()` | Counts rows, so it counts both. |
| `with_columns(copy=agg.Col("coupon"))` | Keeps what it read: null stays null, missing stays missing. |

The rule of thumb: every step that decides something treats the two as the same. Only `to_list()` shows the difference, and the exports hide it. To find out which one a document has, filter with `$exists`.
