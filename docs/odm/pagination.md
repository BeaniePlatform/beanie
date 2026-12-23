# Pagination

`paginate()` returns one page of a query as a `Page`. It has three modes. Pick the mode by the argument you pass.

```python
from beanie import Document


class Product(Document):
    name: str
    price: float


page = (
    await Product.find(Product.price > 3).sort("price").paginate(limit=20)
)

page.items  # list[Product], at most 20
page.total  # 135, the whole query
page.next  # a cursor for the next page, None on the last page
page.has_more  # True
```

`Page` (`from beanie.queries import Page`) is a Pydantic model: it serializes to JSON, and `Page[Product]` works as a response model in any web framework.

| Field | Meaning |
|---|---|
| `items` | The documents of this page. |
| `total` | How many documents the whole query has, or `None` when not counted. |
| `limit` | The page size you asked for. |
| `skip` | The offset, in the `skip` mode only. |
| `next` | The cursor for the next page. `None` on the last page. |
| `has_more` | Whether there is a next page. |

The query is not changed by `paginate()`: you can keep using it. The `id` is added as the last sort key, so the order is always the same, even when many documents have the same price. A query without `sort()` is not an error: it is ordered by `_id`, in every mode (`paginate()` is sugar over `sort()`, `skip` and `limit`), and your own sort always comes first.

## The three modes

| Mode | Cost at depth | Extra queries | `total` default | List-field sort |
|---|---|---|---|---|
| `skip` | Linear (scans skipped rows) | 1 count query (unless `count=False`) | Counted | Yes |
| `cursor` | Constant (index range) | None (unless `count=True`) | `None` | No (`QueryError`) |
| `after` | Constant (index range) | 2 anchor lookups | `None` | No (`QueryError`) |

### `skip`: numbered pages

```python
page = (
    await Product.find().sort("name").paginate(limit=20, skip=40)
)  # page 3
```

Use it when the user can jump to "page 7". `total` is counted by default, so you can show "page 3 of 7". Pass `count=False` to skip the count.

MongoDB reads and drops every skipped document, so the deeper the page, the slower it gets (see [`cursor.skip()`](https://www.mongodb.com/docs/manual/reference/method/cursor.skip/) in the MongoDB manual, which recommends range queries instead). For lists you scroll through, use `cursor`.

### `cursor`: from the last page

```python
first = await Product.find().sort("price").paginate(limit=20)
second = (
    await Product.find().sort("price").paginate(limit=20, cursor=first.next)
)
```

`next` is a string that holds the sort values and the `id` of the last document. The next page is a range query ("price above this, or the same price and a bigger id"), which MongoDB answers from the sort index. Page 1000 costs the same as page 1, and a document added or deleted meanwhile does not make you see an item twice or miss one.

- Works with a sort by fields that hold one value in a document: one field or several, ascending or descending, with missing values. A sort field that holds a list, or a path through a list of models (`items.price`), is refused with a `QueryError` for `cursor=` and `after=`: a document has several values there, so pages would lose or repeat rows. Page such a sort with `skip=`. A projection model that leaves the sort field out is refused at once, before the query runs, in every mode.
- No `total` unless you pass `count=True`. A count is a separate query on the whole result.
- Pass the same filter and sort as for the first page. A cursor made for another sort raises `CursorError`, and so does a damaged string.
- The cursor is plain base64 of JSON, not a secret and not signed. Changing it only moves the window over data the caller can read anyway.
- A cursor holds only values Beanie writes: text, numbers, dates, ids, binary data and lists of them. A cursor with anything else (a dict, a regular expression, code) is `CursorError`, so a query sorted by an embedded document cannot be paged with `cursor`: use `skip` or `after`. A query sorted by a list of lists cannot be paged with `cursor` or `after` (see the first point): use `skip`.

### `after`: from a known document

```python
page = (
    await Product.find()
    .sort("price")
    .paginate(limit=20, after=last_product.id)
)
```

You give the id of the last document you saw, and Beanie reads its sort values from the database. Same range query as `cursor`, with these differences:

- two more queries per page, to check that the document is one of the query and to read it;
- `AnchorNotFoundError` if it was deleted since;
- if the sort values of that document changed meanwhile, the window shifts, because the new values are used. A cursor keeps the old ones.

Use it when the id is all you have, for example when the client sends the id of the last row. The `id` can be an `ObjectId` or its text.

## Errors

| Error | When |
|---|---|
| `QueryError` | `limit` below 1 or above 9223372036854775806, `skip` below 0 or above 9223372036854775806, a `limit` or `skip` that is not a whole number (a text, a decimal number, a `bool`), an invalid `after=` id value, sorting by a list field under `cursor=`/`after=`, calling `paginate()` on `.raw()` or `on_error=OnError.COLLECT`, two modes at once, or a projection without the fields of the sort. |
| `CursorError` | The cursor is damaged, or was made for another sort order. |
| `AnchorNotFoundError` | `after=` points to a document that does not exist, or that the query does not find (outside its filter, or marked deleted): the answer is the same, so it does not tell whether such a document exists. |

All three come from `BeanieError`.

## With a projection

A projection works if the projection model has the fields of the sort and the id (`id: PydanticObjectId = Field(alias="_id")`). The cursor is made from the results, so the fields must be there. Otherwise you get a `QueryError` that names the missing field, before any command is sent: the check runs on the final sort (the keys of the query, then the id), also when the query has no sort, so a projection without the id is refused at once too.

## FastAPI

`beanie.fastapi` has a dependency that reads `limit`, `skip`, `cursor` and `after` from the query string. See [FastAPI](../batteries/fastapi.md).
