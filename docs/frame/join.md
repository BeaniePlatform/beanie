# Join and explode

## join

`join()` adds the fields of another collection to each row. It finds the matching document with `left_on` (a field of the current rows) and `right_on` (a field of the other collection, `_id` by default). The matching document is placed in a field, and each row stays one row.

```python
rows = await (
    Product.find().frame()
    .join(Supplier, left_on=Product.supplier_id, as_="sup", how="left")
    .sort("name")
    .select("name", "sup.name")
    .to_list()
)
# [{"_id": ..., "name": "Ham"},
#  {"_id": ..., "name": "Milka", "sup": {"name": "Beta"}},
#  {"_id": ..., "name": "Steak", "sup": {"name": "Acme"}}, ...]
```

`as_` names the new field. Without it, Beanie uses the class name in lower case, here `supplier`. A name that is already a column of the rows is refused, it never replaces the column: a `Shipment` with its own field `supplier` that joins `Supplier` without `as_` raises

```text
QueryError: as_='supplier' would replace the column 'supplier'; give the joined documents another name with as_
```

Give the joined documents another name with `as_` (`as_="sup"`).

`how` is `"inner"` (the default, rows without a match are dropped) or `"left"` (they stay). Any other value, such as `"right"` or `"outer"`, raises `QueryError`.

| Argument | Meaning |
|---|---|
| `other` | The document class to join. |
| `left_on` | The field of the current rows that holds the key. |
| `right_on` | The field of the other class that holds the key. Default `_id`. |
| `how` | `"inner"` (default) drops rows without a match. `"left"` keeps them, the new field is missing. |
| `as_` | The name of the new field. |
| `with_deleted` | `False` (default) leaves the rows of the other class that are marked deleted out, if it has soft delete. `True` adds them. |

### Soft delete

When the other class has [soft delete](../odm/soft-delete.md), `join()` and `lookup()` match only the rows that are not marked deleted, as `find()` and a link do. A product whose supplier is deleted is a product without a supplier: an inner join drops it, a left join keeps it without the new field. To match the deleted rows too, pass `with_deleted=True`:

```python
rows = await (
    Product.find().frame()
    .join(Supplier, left_on="supplier_id", how="left", with_deleted=True)
    .to_list()
)
```

`with_deleted=True` for a class without soft delete raises `QueryError`, because it has nothing to bring back.

An inner join leaves out the products that have no supplier:

```python
await (
    Product.find().frame()
    .join(Supplier, left_on="supplier_id", how="inner")
    .select("name")
    .sort("name")
    .to_list()
)
# Ham is missing: it has no supplier
```

You can use the joined fields in later steps:

```python
await (
    Product.find().frame()
    .join(Supplier, left_on=Product.supplier_id, how="inner")
    .filter({"supplier.country": "CR"})
    .select("name", "supplier.name")
    .to_list()
)
```

### Lift the joined fields to the top

The joined document stays a nested object, so the row is not flat. To get plain columns, read the path with `agg.Col` in `select()` or `with_columns()`:

```python
from beanie import agg

await (
    Product.find().frame()
    .join(Supplier, left_on=Product.supplier_id, how="inner")
    .select("name", supplier_name=agg.Col("supplier.name"))
    .to_list()
)
# [{"_id": ..., "name": "Steak", "supplier_name": "Acme"}, ...]
```

`select()` keeps only the fields you name. `with_columns(supplier_name=agg.Col("supplier.name"))` keeps all fields and adds one. A plain string in a keyword is a text value, see [Columns](columns.md#text-is-a-value).

## lookup

`lookup()` is the same join, but the matches stay as a list in the new field. The rows have the shape that MongoDB's `$lookup` gives. Use it when one row can have several matches and you want all of them.

```python
await (
    Product.find().frame()
    .filter(Product.name == "Steak")
    .lookup(Supplier, left_on=Product.supplier_id)
    .select("name", "supplier")
    .to_list()
)
# [{"_id": ..., "name": "Steak",
#   "supplier": [{"_id": ..., "name": "Acme", "country": "CR"}]}]
```

`join()` is `lookup()` followed by a step that turns the list into one row per match.

## explode

`explode(field, *, keep_empty=False, index=None)` turns a list field into one row for each element. By default (`keep_empty=False`), rows with an empty list, `None`, or a missing field are dropped.

- Pass `keep_empty=True` (`preserveNullAndEmptyArrays`) to keep rows whose list is empty or missing.
- Pass `index="pos"` (`includeArrayIndex`) to add a column holding each element's zero-based position in the original list.

```python
await (
    Product.find().frame()
    .filter(Product.name == "Tony's")
    .explode(Product.tags, keep_empty=True, index="pos")
    .select("name", "tags", "pos")
    .to_list()
)
# [{"_id": ..., "name": "Tony's", "tags": "sweet", "pos": 0},
#  {"_id": ..., "name": "Tony's", "tags": "dark", "pos": 1}]
```

A common use is to count the elements of a list field over all documents:

```python
await (
    Product.find().frame()
    .explode(Product.tags)
    .group_by(Product.tags)
    .agg(n=agg.Count())
    .to_list()
)
```

## Links

A model with a `Link` field needs no join. A Frame of the model opens the link where a step needs it, and the row then holds the linked document in place of the reference.

```python
from beanie import Document
from beanie.fields import Link
from beanie.queries import Frame


class Order(Document):
    total: float
    customer: Link[Customer]


rows = await Frame(Order).select("total", "customer.name").to_list()
# [{"_id": ..., "total": 5.0, "customer": {"name": "Ann"}}]
```

A link is opened when:

- a step goes inside it (`"customer.name"`, `Order.customer.name`, also in `filter()` and in an expression), the lookup comes just before that step;
- it is still in the rows at the end (no `select()` or `group_by()` took it away), the lookup comes last, after the sort and the limit, so only the returned rows are looked up.

A link is not opened for `count()`, for a `select()` that leaves it out, or for `group_by(Order.customer)`: that groups by the stored reference, not by the whole document. The first level is opened; a link inside the linked document stays a reference. A list of links (`list[Link[Lock]]`) comes back as a list of documents, in the order of the linked collection and not of the list (this is how `$lookup` works). A row without a link stays in the result.

A path through a link is checked against the linked model in the attribute form: `Order.customer.nmae` raises `QueryError` with `did you mean 'name'?`. A text path below a link (`"customer.nmae"`) is not checked.

`Frame(Order, links=False)` turns it off and leaves the link as it is stored. In such a Frame the text key `"customer._id"` in a filter is the id of the stored reference (`customer.$id`), as in `find()` without `fetch_links`; when the Frame opens the link, the key stays `customer._id` and reads the id of the linked document. A Frame made from `find(fetch_links=True)` keeps what the find query opened and adds nothing.

A Frame by collection name, as the MCP `code` mode has it (`frame("orders")`), has no model and does not know links. For a bare database the link is a reference with `$ref` and `$id`, and you join it with `lookup()` or `join()`.
