# Recipes

Short answers to common questions. Every result below comes from a run on a real database, with these models:

```python
import datetime

from beanie import Document, agg
from beanie.fields import PydanticObjectId


class Customer(Document):
    name: str
    country: str


class Product(Document):
    name: str
    category: str
    price: float


class Order(Document):
    customer_id: PydanticObjectId
    placed: datetime.datetime
    total: float
    status: str
```

The data: seven products (coffee and tea), four customers (Ann and Bob in NL, Eva and Tom in DE), and eight orders between 1 and 9 March 2026. Tom has no orders. Rows are shown without `_id`, and `.sort(...)` is added where the order of rows would otherwise be open.

## The two most expensive products of each category

A rank inside the category, then keep the first two:

```python
await (
    Product.find()
    .frame()
    .with_columns(
        place=agg.Rank().over(partition_by=Product.category, sort="-price")
    )
    .filter(agg.Col("place") <= 2)
    .sort("category", "place")
    .select("category", "name", "price", "place")
    .to_list()
)
# {"category": "coffee", "name": "mocha",  "price": 5.0, "place": 1}
# {"category": "coffee", "name": "latte",  "price": 4.5, "place": 2}
# {"category": "tea",    "name": "matcha", "price": 6.0, "place": 1}
# {"category": "tea",    "name": "sencha", "price": 3.5, "place": 2}
```

Two products with the same price share a rank, so a category can give more than two rows. Use `agg.RowNumber()` instead of `agg.Rank()` to get exactly two.

## The share of each order in the total

A window over all rows needs no `sort`. Put the window inside the division:

```python
await (
    Order.find()
    .frame()
    .with_columns(
        share=Order.total / agg.Sum(Order.total).over(window="all")
    )
    .select("total", "share")
    .to_list()
)
# {"total": 20.0, "share": 0.0888...}
# {"total": 35.0, "share": 0.1555...}
# ...
```

To see the total next to the share, make it a column first (`with_columns(all=agg.Sum(Order.total).over(window="all"))`), then divide by `agg.Col("all")` in the next `with_columns`. Both forms give the same shares.

## Revenue for each month

```python
await (
    Order.find().frame()
    .time_bucket(Order.placed, "month")
    .agg(revenue=agg.Sum(Order.total), n=agg.Count())
    .sort("bucket")
    .to_list()
)
# {"bucket": datetime(2026, 3, 1), "revenue": 225.0, "n": 8}
```

## A running total for each customer

```python
await (
    Order.find()
    .frame()
    .with_columns(
        running=agg.Sum(Order.total).over(
            partition_by=Order.customer_id,
            sort=Order.placed,
            window="running",
        )
    )
    .sort("customer_id", "placed")
    .select("customer_id", "total", "running")
    .to_list()
)
# Ann:  20.0 -> 20.0,  35.0 -> 55.0,  50.0 -> 105.0,  30.0 -> 135.0
# Bob:  10.0 -> 10.0,  25.0 -> 35.0
# Eva:  15.0 -> 15.0,  40.0 -> 55.0
```

## The change from the previous order of the same customer

```python
await (
    Order.find()
    .frame()
    .with_columns(
        prev=agg.Shift(Order.total, -1).over(
            partition_by=Order.customer_id, sort=Order.placed
        )
    )
    .with_columns(change=Order.total - agg.Col("prev"))
    .sort("customer_id", "placed")
    .select("total", "prev", "change")
    .to_list()
)
# Ann: 20.0 (prev None), 35.0 (prev 20.0, change 15.0), 50.0 (35.0, 15.0), 30.0 (50.0, -20.0)
```

The first order of a customer has no previous one, so `prev` and `change` are `None`.

## A daily series without gaps

Days with no orders are not in the data. `densify` adds the days, `fill_null` puts 0 in them:

```python
await (
    Order.find()
    .frame()
    .time_bucket(Order.placed, "day")
    .agg(revenue=agg.Sum(Order.total))
    .densify("bucket", step=1, unit="day")
    .fill_null(revenue=0)
    .sort("bucket")
    .to_list()
)
# 1 March: 20.0   2: 45.0   3: 0   4: 0   5: 65.0   6: 25.0   7: 0   8: 0   9: 70.0
```

Without `densify` the series has five rows: 1, 2, 5, 6 and 9 March.

## A moving average over the last 3 days

Run on the gap-free series above. A window by value counts days, not rows, so a missing day would not count as a row but still moves the window:

```python
await (
    Order.find()
    .frame()
    .time_bucket(Order.placed, "day")
    .agg(revenue=agg.Sum(Order.total))
    .densify("bucket", step=1, unit="day")
    .fill_null(revenue=0)
    .with_columns(
        avg3=agg.Avg("revenue").over(
            sort="bucket", window=agg.Range(-2, 0, unit="day")
        )
    )
    .sort("bucket")
    .to_list()
)
# 1 March: 20.0  -> 20.0
# 2 March: 45.0  -> 32.5
# 3 March: 0     -> 21.67
# 4 March: 0     -> 15.0
# 5 March: 65.0  -> 21.67
```

## A smoothed daily series

The exponential moving average weighs newer days more. It needs no window and no gap filling:

```python
await (
    Order.find()
    .frame()
    .time_bucket(Order.placed, "day")
    .agg(revenue=agg.Sum(Order.total))
    .with_columns(
        ema=agg.ExpMovingAvg("revenue", alpha=0.5).over(sort="bucket")
    )
    .sort("bucket")
    .to_list()
)
# revenue 20.0, 45.0, 65.0, 25.0, 70.0
# ema     20.0, 32.5, 48.75, 36.875, 53.4375
```

## Customers who never ordered

```python
await (
    Customer.find().frame()
    .lookup(Order, left_on="_id", right_on="customer_id", as_="orders")
    .filter(agg.Size("orders") == 0)
    .select("name", "country")
    .to_list()
)
# {"name": "Tom", "country": "DE"}
```

## Customers and revenue for each country

`join` brings the customer into each order as a nested object, so its fields are read as `c.country`:

```python
await (
    Order.find()
    .frame()
    .join(Customer, left_on="customer_id", right_on="_id", as_="c")
    .group_by("c.country")
    .agg(
        customers=agg.CountDistinct("customer_id"),
        revenue=agg.Sum(Order.total),
    )
    .sort("country")
    .to_list()
)
# {"country": "DE", "customers": 1, "revenue": 55.0}
# {"country": "NL", "customers": 2, "revenue": 170.0}
```

## Revenue by country and status, as a table

```python
await (
    Order.find().frame()
    .join(Customer, left_on="customer_id", right_on="_id", as_="c")
    .pivot(index="c.country", on="status", value=agg.Sum(Order.total))
    .to_list()
)
# {"country": "DE", "paid": 55.0}
# {"country": "NL", "paid": 160.0, "cancelled": 10.0}
```

The values of `on` become column names, so two of them must not give one name. A value that equals the name of the index column (`pivot(index="status", on="name")` with a product called `status`), a missing value together with null or with the text `(none)` (a missing value is the column `(none)`), or `1` together with `"1"` fail with `QueryError` (a `MalformedQueryError`, with a hint) before the rows are read, whatever steps follow the pivot. That holds on every way the stages run: `to_list()`, `to_aggregation_query()`, `explain("executionStats")`, and the tools of the MCP server and the admin panel (a pipeline and code as text). Polars refuses the first case too. Rename the index or filter the value.

The check costs one extra aggregate for each pivot, with the same time limit and in the same session: it reads the same rows once more, groups the distinct pairs of index and value of `on` (there is no accumulator of the cells in front of it), and gives at most one row, the first clash found. It is made just before the read, not inside it: a document written in between can still make two columns merge (the last one wins). A pivot is a table of a short list of values, so keep `on` to few distinct values. Stages that you take with `get_aggregation_pipeline()` and send with the driver yourself are not checked.

A combination with no orders (DE and `cancelled`) is a missing field, not 0. `to_pandas()` and `to_polars()` show it as a null. Put `fill_null(cancelled=0)` after the pivot if you want 0 in the table.

## The last order of each customer

Sort newest first, then take the first value of each group:

```python
await (
    Order.find().frame()
    .sort("-placed")
    .group_by("customer_id")
    .agg(last=agg.First(Order.placed), total=agg.First(Order.total))
    .to_list()
)
# Ann: 9 March, 30.0     Bob: 6 March, 25.0     Eva: 9 March, 40.0
```

The groups come back in no fixed order. Add `.sort("customer_id")` when you need one.

## The best customers

```python
await (
    Order.find().frame()
    .filter(Order.status == "paid")
    .group_by("customer_id")
    .agg(revenue=agg.Sum(Order.total), n=agg.Count())
    .sort("-revenue")
    .limit(2)
    .to_list()
)
# Ann: revenue 135.0, 4 orders     Eva: revenue 55.0, 2 orders
```

## Orders by size

Boundaries are `[0, 20, 40, 100]`. A row goes into the range that starts at or below its value, and the column `bucket` holds that start:

```python
await (
    Order.find().frame()
    .bucket(Order.total, boundaries=[0, 20, 40, 100])
    .agg(n=agg.Count())
    .to_list()
)
# {"bucket": 0,  "n": 2}     (10 and 15)
# {"bucket": 20, "n": 4}     (20, 25, 30, 35)
# {"bucket": 40, "n": 2}     (40 and 50)
```

A value outside the boundaries (or a null) stops the run with a server error. Give `default="other"` to collect those rows in one more bucket.

## The median order

```python
await (
    Order.find()
    .frame()
    .group_by()
    .agg(median=agg.Median(Order.total))
    .value()
)
# 27.5
```

`agg.Median` is exact: for an even count it is the mean of the two middle values, as in pandas. It keeps the values of a group in memory, so for a very large group write `agg.Median(Order.total, approximate=True)`, which is fast, answers one of the values and needs MongoDB 7.0 or newer. Anything else that is one number works the same way with `value()`.

## Do two columns move together

The correlation of price and volume for each ticker:

```python
await (
    Price.find().frame()
    .group_by("ticker")
    .agg(r=agg.Corr(Price.price, Price.volume))
    .sort("ticker")
    .to_list()
)
# {"ticker": "A", "r":  0.927}
# {"ticker": "B", "r": -0.998}
```

`agg.Cov` is the sample covariance and `agg.CovPop` the population one, and both also work in a window (`agg.Cov(x, y).over(sort="day", window=3)`). Only the rows where both fields are numbers count. `agg.Corr` is null for a group with fewer than two pairs or with a constant column. It has no window form: make the `Cov`, `Std` and `Std` columns and divide in the next step. Guard a constant column, the division by a zero `Std` is an error on the server.

MongoDB has no covariance accumulator for `$group`, so `agg.Corr` is worked out from sums, which loses digits when the values are large next to their spread. Measured: about 1e-9 for values in the thousands, about 1e-6 at a hundred thousand with a spread of 1, and a null (never a wrong number) when the values are a million with a spread of 1. Subtract a typical value first (`with_columns(x=agg.Col("price") - 1_000_000)`) if your data is like that.

## Hand the result to pandas

Cut the data in the database, take the small result into a table:

```python
table = await (
    Order.find().frame()
    .group_by("status")
    .agg(n=agg.Count())
    .to_pandas()
)
#       status  n
# 0  cancelled  1
# 1       paid  7
```

Install the library first: `pip install 'beanie[pandas]'`. See [Frame](index.md#pandas-polars-and-arrow).
