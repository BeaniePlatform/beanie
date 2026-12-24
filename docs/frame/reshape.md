# Reshape

Steps that change which rows there are, or turn columns into rows: `unique`, `concat`, `unpivot` and `describe`. The examples use these models:

```python
class Order(Document):
    customer_id: int
    status: str
    paid: float
    refunded: float


class ArchivedOrder(Document):
    customer_id: int
    status: str
    paid: float
    refunded: float

    beanie_config = DocumentConfig(name="archived_orders")
```

## unique

`unique(*fields, keep="first")` gives one row for each different combination of the fields, and keeps the whole row. `distinct` is another name.

```python
await Order.find().frame().unique(Order.customer_id).to_list()
# one order of each customer, with all its fields

await Order.find().frame().sort("-paid").unique("customer_id").to_list()
# the order with the highest payment of each customer
```

- `keep` says which row of a group stays: `"first"` or `"last"` of the order at that point. Sort before `unique` to choose.
- Without fields, whole documents are compared (take `_id` away first with `drop("_id")`, as it is different in every document).
- The order of the result is not defined, and the rows of one group are held in memory while the step runs, so `unique` over whole large documents costs memory.

## concat

`concat(other)` adds the rows of another model, of a collection by name, or of another Frame with its own steps. `union` is another name.

```python
rows = await (
    Order.find().frame()
    .concat(ArchivedOrder)                       # all archived orders too
    .group_by("status")
    .agg(n=agg.Count())
    .to_list()
)

recent = ArchivedOrder.find(ArchivedOrder.paid > 100).frame().limit(10)
await Order.find().frame().concat(recent).to_list()
```

The order of the rows is not defined. The fields of the two sides do not have to match: a row keeps the fields it has.

A model with [soft delete](../odm/soft-delete.md) adds only the rows that are not marked deleted. `concat(Archive, with_deleted=True)` adds all of them. A collection given by name has no model and is not filtered, and `with_deleted` is refused for it. A Frame brings its own filters.

## unpivot

`unpivot(on=[...], index=[...], variable_name="variable", value_name="value")` turns columns into rows: one row for each field of `on` and each source row. The fields of `index` stay. Everything else, `_id` included, is dropped. Name the fields of `on` explicitly (after `pivot`, `concat`, or `raw_stage` a Frame's columns depend on the data). `on` and `index` take a list, or one field as a text (`on="paid"` is one field, not its letters); `time_bucket(by=...)` and the `partition_by` of the fill steps and `densify` work the same way.

```python
await (
    Order.find().frame()
    .unpivot(on=["paid", "refunded"], index=["customer_id"])
    .to_list()
)
# [{"customer_id": 7, "variable": "paid", "value": 40.0},
#  {"customer_id": 7, "variable": "refunded", "value": 0.0}, ...]
```

A row that lacks a field of `on` has no `value` in its line.

## describe

`describe(*fields)` gives one row for each field with `count` (values that are not null), `null_count`, `mean`, `std`, `min` and `max`. Add `median=True` for a `median` column between `min` and `max`.

```python
await Order.find().frame().describe("paid", "status", median=True).to_list()
# [{"column": "paid", "count": 3000, "null_count": 0, "mean": 418.6, "std": 289.1,
#   "min": 4.4, "median": 371.8, "max": 1500.0},
#  {"column": "status", "count": 3000, "null_count": 0, "mean": None, "std": None,
#   "min": "cancelled", "median": None, "max": "refunded"}]
```

- `mean` and `std` are null for a field that is not a number.
- The median is approximate and needs MongoDB 7.0, so `median` is off by default and `describe` works on MongoDB 6.0.
- Name at least one field. With no rows at all, the result has no rows.
