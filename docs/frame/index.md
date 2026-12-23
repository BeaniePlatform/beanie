# Frame

Frame builds MongoDB aggregation pipelines with chained method calls. You say what you want in steps: filter, select, group, join, sort. Frame turns the steps into a pipeline and runs it. The method names follow the Python library Polars.

Use Frame when you need results that are not whole documents: totals per group, joined rows, computed columns. For plain documents use [find](../odm/find.md). [Errors and explain](errors.md) says what each error means and how to read a plan. [Time series](series.md) is the path from gaps to moving averages. [The tutorial](tutorial.md) is one path from raw orders to a daily series. [Recipes](recipes.md) solve common tasks with real results, and [Longer patterns](patterns.md) the ones that take many steps (sessions, streaks, cohorts, interpolation). [Same word, other meaning](pandas-polars.md) lists the names that Frame shares with pandas and Polars and that do not mean the same. [Sensitive fields and Frame](sensitive.md) says what a Frame returns for a `Sensitive` field. [When to use Frame](when.md) compares the ways to read data and says how null and a missing field behave. If you already have a pipeline written as dictionaries, [aggregate](../odm/aggregate.md) runs it as it is.

The examples in this section use these models:

```python
from beanie import Document
from beanie.fields import PydanticObjectId


class Supplier(Document):
    name: str
    country: str


class Product(Document):
    name: str
    category: str
    price: float
    qty: int = 0
    tags: list[str] = []
    supplier_id: PydanticObjectId | None = None
```

## Start a Frame

Call `frame()` on a find query. The find query goes into the Frame: its conditions become the first filter, and its `fetch_links`, sort, skip and limit are kept too.

```python
from beanie import agg

rows = await (
    Product.find(Product.qty > 0)
    .frame()
    .group_by(Product.category)
    .agg(total=agg.Sum(Product.price), n=agg.Count())
    .sort("-total")
    .to_list()
)
# [{"category": "meat", "total": 40.0, "n": 2},
#  {"category": "choc", "total": 5.0, "n": 1}, ...]
```

`Product.find()` with no conditions starts from all documents.

### Soft delete

A Frame of a model with [soft delete](../odm/soft-delete.md) leaves the deleted documents out, as `find()` does. `Frame(Note)` and `Note.find().frame()` give the same rows. To see the deleted ones too, start from a query that asks for them:

```python
rows = await Note.find(with_deleted=True).frame().to_list()
```

`join()`, `lookup()` and `concat()` of a model with soft delete leave the deleted rows of the added side out too. Pass `with_deleted=True` to bring them back: `join(Customer, left_on="customer_id", with_deleted=True)`.

A Frame by collection name, as the MCP `code` mode has it (`frame("notes")`), has no model, so it cannot know and shows every document.

### A family of classes

A Frame of a class in a [family](../odm/inheritance.md) reads the documents of that class and of its children, not of the whole family. With `Animal` as the root, `Dog(Animal)` and `Cat(Animal)`, `Frame(Animal)` reads all of them, `Frame(Dog)` reads the dogs only, and the cats are not in it. `Dog.find().frame()` keeps the rule of the `find()`: the dogs only, or the dogs and their children with `with_children=True`. `concat(Dog)`, `join(Dog, ...)` and `lookup(Dog, ...)` add the same rows: the dogs and their children, not the whole family.

```python
from beanie.queries import Frame

await Frame(Dog).to_list()  # dogs and their puppies
await Animal.find(with_children=True).frame().to_list()  # the whole family
```

## Chain steps

Every step returns a new Frame and never changes the one it was called on, as a step of pandas or Polars does. You can chain as many as you need, and steps run in the order you write them. Keep the result of a step: calling a step and throwing its result away does nothing.

Because a Frame stays as it is, a base can be built once and used again:

```python
from beanie import agg
from beanie.queries import Frame

base = Frame(Order).group_by("customer").agg(pieces=agg.Sum("pieces"))

top = await base.sort("-pieces").limit(10).to_list()   # the ten best
rows = await base.filter(agg.Col("pieces") > 5).to_list()   # not cut to ten
```

Running a Frame (`to_list()`, `value()`, `explain()`, the exports) does not change it either, so the same Frame can run again or take more steps. A step is cheap: it copies the list of its steps, not any documents. `set_session(session)` works the same way, also on the Frame of `Model.find().frame()`: it returns a new Frame that runs in that session.

| Step | What it does | Page |
|---|---|---|
| `filter()` | Keep the rows that match. | [Columns](columns.md) |
| `select()` | Keep only some fields. | [Columns](columns.md) |
| `with_columns()` | Add or change computed fields. | [Columns](columns.md) |
| `sort()`, `limit()`, `skip()` | Order and cut the rows. | [Columns](columns.md) |
| `group_by().agg()` | Group rows and compute totals. | [Group](group.md) |
| `join()`, `lookup()` | Add fields of another collection. Links of a model are opened by themselves. | [Join](join.md) |
| `explode()` | One row for each element of a list. | [Join](join.md) |
| `rename()`, `fill_null()`, `drop_nulls()` | Rename fields and handle missing values. | [Columns](columns.md#rename-drop_nulls-and-fill_null) |
| `forward_fill()`, `backward_fill()` | Close the gaps of an ordered series. | [Columns](columns.md#forward_fill-and-backward_fill) |
| `densify()` | Add the rows a series lacks. | [Columns](columns.md#densify) |
| `unique()`, `concat()`, `unpivot()`, `describe()` | Distinct rows, more rows, columns to rows, statistics. | [Reshape](reshape.md) |
| `raw_stage()` | Add any pipeline stage as a dictionary. | [Reference](reference.md) |

## Run it

`await frame.to_list()` runs the pipeline and returns the rows. `to_list(length)` returns at most `length` rows.

Without a projection model, each row is a dictionary. The `_id` field is in the row unless the pipeline removes it. Pass a Pydantic model to get objects:

```python
from pydantic import BaseModel


class CategoryTotal(BaseModel):
    category: str
    total: float


rows = await (
    Product.find()
    .frame(projection_model=CategoryTotal)
    .group_by(Product.category)
    .agg(total=agg.Sum(Product.price))
    .sort("category")
    .to_list()
)
# [CategoryTotal(category="choc", total=8.0), ...]
```

mypy and pyright see `to_list()` as `list[CategoryTotal]`, so `rows[0].total` is typed as a `float`.

A Frame is a builder, so `await frame` and `await frame.count()` raise `UsageError` that names `to_list()` and `value()`; `count()` adds a counting stage and returns a Frame, use `await Product.find().count()` for a number.

`frame()` also takes `session`, `ignore_cache`, `with_deleted`, and `with_children`, and passes other keyword arguments to pymongo. A `Frame` also remembers the active `Model.beanie_model.database("name")` / `Database` context at construction time.

## One value

`value()` returns the one value of a result that is one row with one column. It is what you want after `count()` or a total without a group:

```python
n = await Product.find().frame().count().value()
# 3
total = (
    await Product.find()
    .frame()
    .group_by()
    .agg(t=agg.Sum(Product.price))
    .value()
)
# 15.5
```

The `_id` of the row is ignored when there is another column. If the result has no row, more than one row, or more than one column, `value()` raises `QueryError` and says what it got. It reads at most two rows.

## Columns

`columns` is the list of column names the result will have, in the order of the rows, before anything runs. It is a good source for table headers:

```python
frame = Order.find().frame().group_by("country").agg(
    n=agg.Count(), total=agg.Sum(Order.total)
)
frame.columns
# ["country", "n", "total"]
```

A fresh Frame lists the stored names of the model (`_id` first, a field with an alias under its alias). It is `None` when the names depend on the data: after `pivot`, `concat` or `raw_stage`, and for a model that takes extra fields. A nested model is one column (`customer`), not its parts. The list is a copy, changing it changes nothing.

## Explain

`explain()` asks MongoDB how it would run the pipeline and returns the answer as a dictionary. It sends the collation, the hint and the max time of the query, so the plan is the one of the real run. A pipeline that the server refuses raises the Beanie error of the driver class (for example `OperationFailure`), with the driver error as its cause. Use it to see if an index is used:

```python
plan = await Product.find().frame().filter(Product.price > 1).explain()
stats = await (
    Product.find().frame()
    .group_by(Product.category).agg(n=agg.Count())
    .explain(verbosity="executionStats")
)
```

`verbosity` is `"queryPlanner"` (the default, nothing runs), `"executionStats"` or `"allPlansExecution"` (the pipeline runs and the answer has the number of documents read).

## Pandas, Polars and Arrow

`to_pandas()`, `to_polars()` and `to_arrow()` run the pipeline and return a table of that library. Install the one you use: `pip install 'beanie[pandas]'`, `'beanie[polars]'` or `'beanie[arrow]'`. Without it Beanie raises `MissingDependencyError` (an `ImportError`) that names the extra. The columns have Python names for every row: the stored `_id` is the column `id`, with a model, a projection model or plain rows (`df["id"]`). A cell is plain data: an `ObjectId` is text, a `Sensitive[T]` value is unwrapped via `.reveal()`, a set is a list (sorted when its items compare, otherwise ordered by type name and text, the same in every run), a `Decimal128` is a `Decimal` (a `float` for `NaN` and `Infinity`, which a decimal column cannot hold), and a `DBRef` or a `Link` is a small dict `{"collection": ..., "id": ...}` (with `database` when the reference has one).

=== "Polars"

    ```python
    table = await (
        Product.find().frame()
        .group_by(Product.category)
        .agg(total=agg.Sum(Product.price))
        .to_polars()
    )
    # shape: (2, 2): category, total
    ```

=== "Pandas"

    ```python
    df = await (
        Product.find().frame()
        .group_by(Product.category)
        .agg(total=agg.Sum(Product.price))
        .to_pandas()
    )
    ```

=== "Arrow"

    ```python
    table = await (
        Product.find().frame()
        .group_by(Product.category)
        .agg(total=agg.Sum(Product.price))
        .to_arrow()
    )
    ```

The three work the same way:

- An `ObjectId` becomes text, and the stored `_id` is the string column `id`.
- A field that some rows lack is null in those rows, and every row has all the columns.
- A nested object stays a dictionary in pandas, a struct in Polars and Arrow.
- No rows give an empty table without columns.
- They read all the rows into memory first, like `to_list()`. For big results cut the rows with `limit()` or `group_by()`.

## See the pipeline

`get_aggregation_pipeline()` returns the pipeline as a list of stages. Use it to check what Frame sends.

```python
frame = (
    Product.find(Product.qty > 0)
    .frame()
    .group_by(Product.category)
    .agg(n=agg.Count())
    .sort("-n")
)
frame.get_aggregation_pipeline()
# [{"$match": {"qty": {"$gt": 0}}},
#  {"$group": {"_id": {"category": "$category"}, "n": {"$sum": 1}}},
#  {"$project": {"_id": 0, "category": "$_id.category", "n": "$n"}},
#  {"$sort": {"n": -1}}]
```

`to_aggregation_query()` gives you the equivalent [aggregate](../odm/aggregate.md) query.
