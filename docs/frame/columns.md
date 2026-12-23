# Filter, select and compute

These steps work on single rows. They keep, drop, add or reorder rows and fields.

## filter

`filter()` keeps the rows that match. It takes the same conditions as `find()`: comparisons on model fields and the operators of `beanie.operators`.

```python
from beanie.operators import In, Or

await (
    Product.find().frame()
    .filter(Product.price > 4, Product.qty > 0)
    .select(Product.name, Product.price)
    .to_list()
)
# [{"_id": ..., "name": "Tony's", "price": 5.0}, ...]

await (
    Product.find().frame()
    .filter(Or(Product.category == "drink", In(Product.name, ["Ham"])))
    .select("name")
    .to_list()
)
```

Several conditions in one call, and several `filter()` calls in a row, are combined with AND.

A comparison of two fields compares the two columns of each row: `.filter(Product.price > Product.cost)` keeps the products that sell above their cost. It works with `>`, `>=`, `<`, `<=`, `==` and `!=`, in `filter()`, in `agg.When` and in a find query. As a Python value, `Product.price == Product.cost` still says whether the two names are the same field, so lists and `in` of fields keep working.

The other side may be arithmetic of fields too: `.filter(Product.price > Product.cost * 1.2)` keeps the products that sell at least 20 percent above their cost. Several conditions are several arguments, and they are joined with AND:

```python
Product.find().frame().filter(
    Product.price > Product.cost * 1.2, Product.stock > 0
)
```

Comparisons can be joined with `&`, `|` and `~`: `.filter((Product.price > 1) & (Product.stock < 5))` is `And(a, b)`, `|` is `Or(a, b)` and `~a` is the opposite of `a`. Put each comparison in parentheses, because Python reads `a > 1 & b < 5` as `a > (1 & b) < 5`; Beanie raises `QueryError` with this hint when a comparison is missing its parentheses.

A `filter()` acts at the place where it stands in the chain. After a `group_by().agg()` it filters the groups:

```python
await (
    Product.find().frame()
    .group_by("category")
    .agg(total=agg.Sum("price"))
    .filter(agg.Col("total") > 10)
    .to_list()
)
# only the groups with a total above 10
```

## select

`select()` keeps only the fields you name. The `_id` field stays unless you remove it with a later step. Names can be model fields or strings. Dotted names reach into nested values, such as `"sup.name"`.

```python
await Product.find().frame().select(Product.name, "price").to_list()
# [{"_id": ..., "name": "Tony's", "price": 5.0}, ...]
```

## with_columns

`with_columns()` adds fields, or replaces them, and keeps all the others. Each keyword is the name of a new field. The value can be:

- a plain value (text, a number), which is the same in every row,
- a model field, which copies that field,
- an arithmetic expression made with `+`, `-`, `*` and `/` on model fields and numbers,
- an `agg` expression such as `agg.Concat(Product.name, "x")`, `agg.Upper(Product.name)` or `agg.Op("$toUpper", Product.name)`.

```python
rows = await (
    Product.find().frame()
    .with_columns(
        sale=Product.price * 0.9,
        plus=Product.price + 1,
        minus=10 - Product.price,
        half=Product.price / 2,
        flag=True,
        copy=Product.name,
    )
    .select("name", "sale", "plus", "minus", "half", "flag", "copy")
    .limit(1)
    .to_list()
)
# [{"_id": ..., "name": "Tony's", "sale": 4.5, "plus": 6.0, "minus": 5.0,
#   "half": 2.5, "flag": True, "copy": "Tony's"}]
```

Expressions can be nested, such as `(Product.price + 1) * 2`. A model field can be combined with a number or with another model field, so `Product.price * Product.qty` is the price times the quantity. Arithmetic operators (`+`, `-`, `*`, `/`) work on numeric and date fields; to join strings, use `agg.Concat(Product.name, "x")`. For text, date, rounding or other MongoDB expressions, use the `agg` helpers (or `agg.Op("$toUpper", Product.name)` for an operator without a helper), or add a raw stage - a raw dict with a `$` key is refused with `OperatorValueError`:

```python
rows = await (
    Product.find().frame()
    .with_columns(
        total=Product.price * Product.qty,
        tagged=agg.Concat(Product.name, "x"),
    )
    .select("name", "total", "tagged")
    .to_list()
)
# [{"_id": ..., "name": "a", "total": 15.0, "tagged": "ax"}]

rows = await (
    Product.find().frame()
    .with_columns(shout=agg.Upper(Product.name))
    .select("shout")
    .to_list()
)
# [{"_id": ..., "shout": "A"}]

rows = await (
    Product.find().frame()
    .with_columns(shout=agg.Op("$toUpper", Product.name))
    .select("shout")
    .to_list()
)
# [{"_id": ..., "shout": "A"}]
```

See [raw_stage](reference.md#raw-stages).

## Text is a value

`select()`, `with_columns()` and `fill_null()` read a keyword value the same way:

| You write | Meaning |
|---|---|
| `Product.price`, `Product.price * 2`, `agg.Upper(Product.name)` | A field or an expression, it is read. |
| `agg.Col("sup.name")` | The value of a path, such as a joined field or a column of an earlier step. |
| `"new"`, `5`, `True` | The value itself, the same in every row. |
| `agg.Lit("price")` | The text `price`, even if the model has a field with that name. |

Plain text is never a path. A text that names a field of the model, or a column made by an earlier step (a join, `with_columns`, `select`, the keys and accumulators of `group_by().agg()`), raises `QueryError`, because it was most likely meant as a path:

```python
.with_columns(label="category")             # QueryError: use agg.Col or agg.Lit
.with_columns(label=agg.Col("category"))    # copies the field
.with_columns(label=agg.Lit("category"))    # writes the text "category"
```

The same holds after `group_by().agg()`. Beanie follows the columns of a group too, so the text of a key or of an accumulator name is refused with a hint:

```python
.group_by(kind="category").agg(revenue=agg.Sum("price")).with_columns(label="revenue")
# QueryError: 'revenue' is a column of the group, and a plain text is a value here.
# To read the column use agg.Col('revenue'), to write the text use agg.Lit('revenue').
```

## rename, drop_nulls and fill_null

```python
await (
    Product.find()
    .frame()
    .rename(price="amount")  # the old name is the keyword
    .fill_null(supplier_id="none")  # null or missing becomes "none"
    .drop_nulls("name")  # keep rows that have a name
    .to_list()
)
```

- `rename(old="new", ...)` renames fields. Two names can be swapped, and a dotted name (`**{"a.b": "c"}`) works.
- `fill_null(field=value, ...)` puts a value where a field is null or missing. Text is text, and a model field is read as that field (`fill_null(name=Product.category)`).
- `drop_nulls(*fields)` keeps the rows that have a value in every named field. Name at least one field to check (`columns` can be `None` after `pivot`, `concat`, or `raw_stage`).
- `select()` also makes new columns: `select("name", amount=Product.price, loud=agg.Upper(Product.name))`.

## forward_fill and backward_fill

The whole path of a time series, from the holes to the averages, is on the page [Time series](series.md).

A series often has gaps. `forward_fill` puts the last known value in a gap, `backward_fill` the next known one. Both need a `sort`, the order that says what "last" means.

```python
await (
    Price.find().frame()
    .forward_fill("price", "volume", sort="day", partition_by="ticker")
    .to_list()
)
# ticker A: price 10, null, null, 13   becomes   10, 10, 10, 13
```

- `sort` is a field, `"-field"` or a list of them. `partition_by` is a field or a list: each value is its own series. Without it all rows are one series.
- A gap is a null or a missing field. A gap with nothing before it (forward) or after it (backward) stays null.
- The names of the columns, of `sort` and of `partition_by` are checked like the other names.
- It is the MongoDB `$fill` stage with the method `locf`. MongoDB sorts the rows to fill them, so they usually come back in the order of `sort`, but nothing promises it: add a `sort()` after it when the order matters to you.

## densify

A series can lack whole rows: no document for day 3. `densify` adds them, then `forward_fill` can carry the values over.

```python
await (
    Price.find()
    .frame()
    .densify("day", step=1, partition_by="ticker")
    .forward_fill("price", sort="day", partition_by="ticker")
    .to_list()
)
# ticker A: days 1, 2, 4   becomes   days 1, 2, 3, 4  (price of day 3 is the one of day 2)
```

- `step` is required. For a date column give a `unit` too: `densify("placed", step=1, unit="day")`. A model field of type date without a `unit`, or of type number with one, is refused when you write the step. The units are millisecond, second, minute, hour, day, week, month, quarter and year.
- Each series spans its own first and last value. With `partition_by` that is each partition (`bounds="partition"`), without it all rows are one series (`bounds="full"`). `bounds="full"` with `partition_by` gives every partition the range of all rows. `bounds=(low, high)` sets the range yourself.
- A new row holds the `field` and the `partition_by` keys only, every other field is missing. Use `forward_fill` or `fill_null` for them.
- It is the MongoDB `$densify` stage. The field must hold numbers or dates in every row.
- On MongoDB 8.0.30, `bounds="full"` together with `partition_by` gave a partition that starts late its first row twice (6.0.28 did not). Give explicit `bounds=(low, high)` for the same range in every partition. See [Time series](series.md#things-to-know).

## Functions

The expression functions of `beanie.agg` (`Abs`, `Upper`, `When` and the others) are subclasses of `agg.AggExpr`, and `agg.AggExpr({"$multiply": ["$price", 0.9]})` wraps a ready MongoDB expression of your own. `Frame.filter()` takes an `AggExpr` or a condition.

`beanie.agg` has functions for text, dates, numbers, missing values and types. Each one takes the field first and gives an expression. An expression works in `with_columns()`, in `filter()` (compared with a value), in `agg.When`, inside accumulators and as a group key.

```python
from beanie import agg

await (
    Order.find()
    .frame()
    .filter(agg.NotNull(Order.placed))
    .with_columns(
        label=agg.Upper(Order.customer.country),
        net=agg.Round(Order.total * 0.8, 2),
        waited=agg.DateDiff(Order.placed, Order.shipped, "day"),
        coupon=agg.Coalesce(Order.coupon, "none"),
    )
    .group_by(
        year=agg.Year(Order.placed)
    )  # a key that is an expression has a name
    .agg(revenue=agg.Sum(agg.Round(Order.total)))
    .to_list()
)
```

A function reads its arguments in two ways. Where it takes a field (the first argument of most), a model field, a path as text (`"items.sku"`) or an expression is a field. Where it takes a value (the pattern of `Contains`, the parts of `Concat`), text is a value: write a field there as a model field, as `agg.Col("name")` for a column made by an earlier step, or as an expression. Text that starts with `$` is still text there.

| Group | Functions |
|---|---|
| Text | `Upper`, `Lower`, `Length`, `Concat`, `Slice(field, start, length=None)`, `Strip(field, chars)`, `ReplaceAll(field, old, new, first=False)` (4.4), `Split`, `Contains(field, pattern, literal=True, ignore_case=False)`, `StartsWith`, `EndsWith` |
| Dates | `Year`, `Month`, `Day`, `Hour`, `Minute`, `Second`, `Weekday` (Monday is 1), each with an optional `timezone`; `DateDiff(start, end, unit, timezone=None)` and `DateAdd(field, amount, unit, timezone=None)`, `DateTrunc(field, unit, every=, timezone=None)` (5.0), `FormatDate(field, format="%Y-%m-%d", timezone=None)`, `ParseDate(field, format, timezone=None, on_error=, on_null=)` |
| Numbers | `Round(field, digits)`, `Abs`, `Ceil`, `Floor`, `Sqrt`, `Pow`, `Mod`, `Least(a, b, ...)`, `Greatest(a, b, ...)`, `Clip(field, low, high)` |
| Missing and types | `Coalesce(field, other, ...)`, `IsNull`, `NotNull`, `Type(field)` (the BSON type name of a value, `"missing"` for a field the row lacks), `Cast(field, "int", on_error=, on_null=)` with the types `double`, `string`, `objectId`, `bool`, `date`, `int`, `long`, `decimal` |
| Other | `At(field, index)` of a list, `Lit(value)`, `Col(name)`, `Op("$operator", *args)` for any other MongoDB operator |

Units are `year`, `quarter`, `month`, `week`, `day`, `hour`, `minute`, `second` and `millisecond`. A wrong unit, type or number of arguments is a `QueryError` when the Frame is built, with the allowed values in the message.

Things to know:

- `Upper` and `Lower` give an empty text for a null, and `Concat` gives null if one part is null.
- `IsNull` is true for a null and for a missing field. `Coalesce` skips both.
- `Length` counts characters, not bytes. `Slice` starts at 0.
- `Contains`, `StartsWith` and `EndsWith` treat the text as plain text; give `literal=False` to `Contains` for a regular expression (PCRE).
- `DateDiff` counts how many unit boundaries lie between the two dates, so 23:30 on Monday and 00:30 on Tuesday are one day apart.
- `Op` refuses the operators that run JavaScript (`$function`, `$accumulator`, `$where`).
- `Op` takes a dict for the operators that want one. A field, `agg.Col(...)` or an expression inside the dict is a reference, as anywhere else: `agg.Op("$regexFind", {"input": agg.Col("name"), "regex": "[0-9]+"})`. A text inside the dict stays as written, so `"$name"` and `"$$value"` are the ones of MongoDB. (Outside a dict a text that starts with `$` is a text.)

## sort, skip and limit

`sort()` takes the same forms as the sort of a find query:

```python
from beanie.queries import SortDirection

await Product.find().frame().sort("-price").to_list()  # string
await Product.find().frame().sort(-Product.price).to_list()  # model field
await (
    Product.find()
    .frame()
    .sort(("price", SortDirection.DESCENDING))
    .to_list()
)
await (
    Product.find().frame().sort("category", "-price").to_list()
)  # several keys
```

A key is a field name, `"+name"`, `"-name"`, a model field, a pair `(name, 1 or -1)` or a list of these. A list is the same as giving the keys one by one. `None`, an empty list on its own, a list inside a list and a call with no key are `QueryError`.

### One sort, `clear_sort()` and `merge`

Calls of `sort()` that follow each other, with no other step between them, are one sort, as in the find query: their keys go into one list, in the order given, and a field may be named once. The sort of the find query that the Frame came from is the first call.

```python
frame = Product.find().frame().sort("-created").sort("name")
# one sort: created descending, then name

frame.sort("created")
# QueryError: the field is named twice; use clear_sort() or merge=True
# (the Frame is not changed by a call that fails)
```

Any other step between two calls (`filter`, `select`, `limit`, `skip`, `group_by` and so on) makes the next call a new sort that orders the result again: `sort("a").limit(3).sort("-b")` takes the first three rows by `a` and orders them by `b`.

- `clear_sort()` removes the last sort. When the last step is not a sort it changes nothing. Only the last sort goes; an earlier one stays.
- `sort(..., merge=True)` puts the keys at the end of the last sort and drops the earlier mention of the same field: after `sort("-created", "name")`, the call `sort("created", merge=True)` gives `name`, then `created` ascending. When the last step is not a sort it is a new sort.
- A field named twice (in one call, or across the calls of one sort) is a `QueryError`, and the Frame stays as it was.
- When the find query has a `skip` or a `limit`, its sort stays: the skip or the limit is a step between, so `clear_sort()` after `.frame()` changes nothing. Call `clear_sort()` on the query before `.frame()`.

This is how to build a sort in steps:

```python
frame = Product.find().frame().sort("category")
if by_price:
    frame = frame.sort("-price")   # a step returns a new Frame, keep it
```

A name must be a field as the database stores it, or a column made by an earlier step (every step has the same rule, see [Errors](errors.md): `'full' is not a column of the result, the field is stored as 'fn'`). The Frame refuses the Python name of a field with an alias (`full` for the stored `fn`) and the text `id` (the id is stored as `_id`; write `"_id"` or `Product.id`), while the sort of a find query sends a text as written and refuses only `id`. A find query that was sorted by the Python name of a field with an alias (`query.sort("full")`, sent as written) fails at `.frame()` with the same error; `query.sort("fn")` and `query.sort(Model.full)` work. A column made by a step (`with_columns(id=...)`, a name from `group_by(...).agg(...)`) works under its own name. A model with child models follows the same rule, and also accepts the fields of its children. When the columns are not known (a model that takes extra fields, after `pivot`, `concat` or `raw_stage`) every name is accepted.

Changed in v3: two calls of `sort()` in a row used to be two steps, so the order was by the last call only. Now they are one sort.

`skip(n)` leaves out the first `n` rows. `limit(n)` keeps the first `n`. `head(n)` is another name for `limit(n)`.

```python
await (
    Product.find()
    .frame()
    .sort(-Product.price)
    .skip(1)
    .head(2)
    .select("name")
    .to_list()
)
# the second and the third most expensive product
```

### tail

`tail(n)` keeps the last `n` rows of the sorted result and leaves them in the order of the sort:

```python
await (
    Product.find()
    .frame()
    .sort("price")
    .tail(2)
    .select("name", "price")
    .to_list()
)
# the two most expensive products, the cheaper one first
```

The database has no order without a `sort`, so `tail` needs one in the pipeline, and it must still decide the order: `group_by`, `unique`, `concat`, `sample`, a window column and `raw_stage` lose the order, and `tail` raises `QueryError` after them. Sort again after such a step. Steps that keep the order (`filter`, `with_columns`, `select`, `drop`, `rename`, `skip`, `limit`) are fine between the `sort` and the `tail`. Under the hood it is the sort turned over, a `$limit`, and the sort again. Rows that are equal for the sort keys come in no fixed order, so add a unique key to the sort when it matters.
