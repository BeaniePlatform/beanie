# Tutorial: from orders to a daily series

One path through Frame with one small shop. You go from raw orders to totals, a join, new columns, a running total and a daily series with a moving average. Every result below comes from a run on a real MongoDB database.

## The shop

```python
import datetime

from beanie import Document, agg
from beanie.fields import PydanticObjectId


class Customer(Document):
    name: str
    country: str


class Order(Document):
    customer_id: PydanticObjectId
    placed: datetime.datetime
    total: float
    status: str
```

Four customers (Ann and Bob in NL, Eva and Tom in DE) and eight orders in March 2026. Tom has no orders, and the last order of Ann is cancelled. Rows are shown without `_id`.

| customer | day | total | status |
|---|---|---|---|
| Ann | 1 | 20 | paid |
| Ann | 2 | 35 | paid |
| Ann | 5 | 50 | paid |
| Ann | 9 | 30 | cancelled |
| Bob | 2 | 10 | paid |
| Bob | 6 | 25 | paid |
| Eva | 3 | 15 | paid |
| Eva | 7 | 40 | paid |

## 1. How much, in one row

`find().frame()` starts a Frame. `group_by()` with no keys makes one group of everything:

```python
await (
    Order.find().frame()
    .group_by()
    .agg(orders=agg.Count(), revenue=agg.Sum(Order.total))
    .to_list()
)
# [{"orders": 8, "revenue": 225.0}]
```

When the answer is one number, `value()` gives it without the list and the dictionary:

```python
await Order.find(Order.status == "paid").frame().count().value()
# 7
```

## 2. A row for each group

Name the key in `group_by`, and the result has the key first, then your columns:

```python
await (
    Order.find().frame()
    .group_by("status")
    .agg(n=agg.Count(), revenue=agg.Sum(Order.total))
    .sort("status")
    .to_list()
)
# {"status": "cancelled", "n": 1, "revenue": 30.0}
# {"status": "paid",      "n": 7, "revenue": 195.0}
```

A cancelled order should not count as revenue. From here on only paid orders are used. `find` filters them before the Frame starts:

```python
paid = Order.find(Order.status == "paid")
```

## 3. Join another collection

Revenue for each country needs the customer. `join` adds the matching customer as a nested object under `as_`, and `"customer.country"` reaches into it:

```python
await (
    paid.frame()
    .join(Customer, left_on=Order.customer_id, as_="customer")
    .group_by("customer.country")
    .agg(revenue=agg.Sum(Order.total), n=agg.Count())
    .sort("revenue")
    .to_list()
)
# {"country": "DE", "revenue": 55.0,  "n": 2}
# {"country": "NL", "revenue": 140.0, "n": 5}
```

The key column is named `country`, the last part of the path. See [Join and explode](join.md) for `how=`, the list form and the name rules.

## 4. A new column

`with_columns` adds a column to every row. `agg.When` is an if:

```python
await (
    paid.frame()
    .join(Customer, left_on=Order.customer_id, as_="customer")
    .with_columns(size=agg.When(Order.total >= 30, "big", "small"))
    .sort("customer.name", "total")
    .select("customer.name", "total", "size")
    .to_list()
)
# {"customer": {"name": "Ann"}, "total": 20.0, "size": "small"}
# {"customer": {"name": "Ann"}, "total": 35.0, "size": "big"}
# {"customer": {"name": "Ann"}, "total": 50.0, "size": "big"}
# {"customer": {"name": "Bob"}, "total": 10.0, "size": "small"}
# ...
```

`"small"` and `"big"` are text values. A text that names a field is refused, see [Text is a value](columns.md#text-is-a-value).

## 5. A running total

A window keeps every row and adds a value computed from the rows around it. Here it is the sum of this order and the earlier ones of the same customer:

```python
await (
    paid.frame()
    .with_columns(
        running=agg.Sum(Order.total).over(
            partition_by=Order.customer_id,
            sort=Order.placed,
            window="running",
        )
    )
    .join(Customer, left_on=Order.customer_id, as_="customer")
    .sort("customer.name", "placed")
    .select("customer.name", "total", "running")
    .to_list()
)
# Ann: 20.0 -> 20.0,  35.0 -> 55.0,  50.0 -> 105.0
# Bob: 10.0 -> 10.0,  25.0 -> 35.0
# Eva: 15.0 -> 15.0,  40.0 -> 55.0
```

`partition_by` is the "for each customer" and `sort` is the order inside it. More in [Analysis](analysis.md).

## 6. A series with a gap

Revenue for each day:

```python
daily = (
    paid.frame()
    .time_bucket(Order.placed, "day")
    .agg(revenue=agg.Sum(Order.total))
    .sort("bucket")
)
await daily.to_list()
# {"bucket": datetime(2026, 3, 1), "revenue": 20.0}
# {"bucket": datetime(2026, 3, 2), "revenue": 45.0}
# {"bucket": datetime(2026, 3, 3), "revenue": 15.0}
# {"bucket": datetime(2026, 3, 5), "revenue": 50.0}
# {"bucket": datetime(2026, 3, 6), "revenue": 25.0}
# {"bucket": datetime(2026, 3, 7), "revenue": 40.0}
```

There is no 4 March, because nothing was sold. A moving average over these rows would count three rows, not three days.

## 7. Fill the gap, then average

`densify` adds the missing day, `fill_null` makes its revenue zero, and a window of the last three rows is now the last three days:

```python
await (
    daily
    .densify("bucket", step=1, unit="day")
    .fill_null(revenue=0)
    .with_columns(
        avg3=agg.Avg("revenue").over(sort="bucket", window=agg.Rows(-2, 0))
    )
    .to_list()
)
# {"bucket": datetime(2026, 3, 1), "revenue": 20.0, "avg3": 20.0}
# {"bucket": datetime(2026, 3, 2), "revenue": 45.0, "avg3": 32.5}
# {"bucket": datetime(2026, 3, 3), "revenue": 15.0, "avg3": 26.67}
# {"bucket": datetime(2026, 3, 4), "revenue": 0,    "avg3": 20.0}
# {"bucket": datetime(2026, 3, 5), "revenue": 50.0, "avg3": 21.67}
# {"bucket": datetime(2026, 3, 6), "revenue": 25.0, "avg3": 25.0}
# {"bucket": datetime(2026, 3, 7), "revenue": 40.0, "avg3": 38.33}
```

The order matters: `densify`, then the fill, then the window. [Time series](series.md) has the pitfalls.

## 8. The biggest and the latest

```python
await paid.frame().sort("-total").head(3).select("total").to_list()
# 50.0, 40.0, 35.0

await paid.frame().sort("placed").tail(2).select("total").to_list()
# 25.0, 40.0    the last two orders, in date order
```

`head(n)` is the first rows of the sort, `tail(n)` the last rows, still in the order of the sort.

## 9. When something is wrong

A name that is not in the model is an error where you write it, with a hint:

```python
Order.find().frame().group_by("statuss")
# QueryError: 'statuss' is not a field of the model or a column of an
#               earlier step; did you mean 'status'?
```

Before you run, `columns` tells what the result will have:

```python
Order.find().frame().group_by("status").agg(n=agg.Count()).columns
# ["status", "n"]
```

And `explain()` shows the plan of MongoDB, for example whether an index is used. See [Errors and explain](errors.md).

## Where to go next

- [Recipes](recipes.md): short answers to common questions.
- [Time series](series.md): gaps, fills, windows by days.
- [Analysis](analysis.md): all the functions and windows.
- [Overview](index.md): `to_pandas()`, `to_polars()`, your own row model.
