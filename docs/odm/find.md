# Finding documents

A find call builds a query. Nothing is sent to MongoDB until you `await` the query, iterate it, or call one of its methods that returns data.

The examples on this page use this model. Run the examples from [Inserting](insert.md) first to have some data.

```python
from pydantic import BaseModel

from beanie import Document


class Category(BaseModel):
    name: str


class Product(Document):
    name: str
    price: float
    category: Category
```

## A call builds the query, await runs it

One rule holds for every call that makes a query, on a model or on a query chain. The call only builds a query object. Nothing reaches the database until you `await` the object, iterate it, or call a method of it that returns data (`to_list()`, `count()`, `exists()`, ...).

```python
query = Product.find(Product.price > 10).skip(10).limit(5)  # nothing sent
products = await query.to_list()  # sent here

delete = Product.delete_all()  # nothing sent
result = await delete  # sent here
```

| Call | Builds | Awaiting it gives |
|---|---|---|
| `Product.find(...)`, `find_many(...)`, `find_all()` | `FindMany` | `list[Product]` (the same as `await query.to_list()`) |
| `Product.find_one(...)` | `FindOne` | the document or `None` |
| `Product.update_all(...)`, `find(...).update(...)`, `find(...).update_many(...)`, `find(...).restore()` | `UpdateMany` | a `WriterResult` (`raw` is the pymongo `UpdateResult`) |
| `find_one(...).update(...)`, `find_one(...).update_one(...)`, `find_one(...).restore()` | `UpdateOne` | a `WriterResult` (`raw` is the pymongo `UpdateResult`) |
| `find(...).upsert(...)` | `UpdateMany` | a `WriterResult` (with `upserted_id` set when `on_insert` was inserted) |
| `find_one(...).upsert(...)` | `UpdateOne` | a `WriterResult` (with `upserted_id` set when `on_insert` was inserted) |
| `Product.delete_all()`, `find(...).delete()`, `find(...).delete_many()` | `DeleteMany` | a `WriterResult` (`raw` is the pymongo `DeleteResult`) |
| `find_one(...).replace_one(...)` | `ReplaceOne` | a `WriterResult` (`None` on a `bulk_writer`) |
| `find_one(...).delete()`, `find_one(...).delete_one()` | `DeleteOne` | a `WriterResult` (`raw` is the pymongo `DeleteResult`) |

A write query (`update`, `upsert`, `delete`, `restore`, `replace_one`, `update_all`, `delete_all`) that is built and never awaited does nothing, and when it is freed it gives one `RuntimeWarning: UpdateMany was created and never awaited (use await)`, like a coroutine that was never awaited. A query that you keep in a variable and await later is not affected, and a step of a chain (`query.update(...)`) counts the query it was called on as used. A method that acts on a document you already hold is not a query: `await product.save()`, `await product.insert()`, `await product.replace()`, `await product.delete()`, `await product.restore()` and `await product.update(...)` run when they are called, so you always `await` them.

A read query (`find`, `find_one`, `aggregate`) that was not awaited is not its result. Its truth value, a plain `for` loop, `len()` and an index such as `[0]` raise `QueryError` with a hint to `await` it.

## Get one document by id

`Document.get()` takes an id and returns the document, or `None` if there is no such document. A string id is converted to the type of the `id` field. Passing `None` as the id is a bug of the caller and raises `QueryError` with a hint.

```python
product = await Product.get("64c1f0a2b3d4e5f607182930")
```

## Find one document

`find_one()` returns the first document that matches the criteria, or `None`.

```python
product = await Product.find_one(Product.name == "Tony's")
```

## Find many documents

`find()` returns a query for all matching documents. `find_many()` does the same, the two names are interchangeable.

```python
query = Product.find(Product.price < 10)
```

Run the query in one of four ways:

```python
# 1. Await the query directly to get all results as a list
products = await query

# 2. Collect all results in a list with to_list()
products = await query.to_list()

# 3. Collect at most 20 results
products = await query.to_list(20)

# 4. Read results one by one
async for product in query:
    print(product.name)
```

## Criteria

Criteria describe which documents match. You can write them in three ways.

**Comparisons on model fields.** Use Python operators on the class attributes: `==`, `!=`, `<`, `<=`, `>`, `>=`. Nested fields work the same way.

```python
await Product.find(
    Product.price >= 5, Product.category.name == "Chocolate"
).to_list()
```

**Operators.** Operators that Python syntax cannot express are in `beanie.operators`: logical (`Or`, `And`, `Nor`, `Not`), comparison (`In`, `NotIn`), element (`Exists`, `Type`), evaluation (`RegEx`, `Text`, `Expr`, `Mod`, `JsonSchema`), array (`All`, `ElemMatch`, `Size`), bitwise (`BitsAllSet`, `BitsAnySet`, `BitsAllClear`, `BitsAnyClear`), and geospatial. The whole list is in [MongoDB operators in Beanie](operators.md).

**A value is not an operator.** MongoDB reads a dict with a key that starts with `$` as operators, not as a value. Beanie refuses such a dict as the value of `==` (and as an element of `All`, or the operand of an expression) with `OperatorValueError`, on any field, so a value that comes from a request cannot turn into a condition:

```python
from beanie.operators import NE

await Product.find_one(Product.name == {"$ne": "x"})  # OperatorValueError
await Product.find_one(NE(Product.name, "x"))  # the comparison you meant
await Product.find_one({"name": {"$ne": "x"}})  # a whole filter as a dict
```

A dict without a `$` key compares as a document, as before, also on a dict field. A dict you pass in `find({...})` is yours: Beanie does not look inside it. Do not send the text of this error to a client: it names the field and the model.

**`Text` has a place limit.** MongoDB accepts `$text` only in the first stage of a pipeline. Beanie moves a `Text` condition to the first stage when it is at the top level of the filter or in one branch of the top-level `And`. A `Text` inside `Or`, or inside an `And` that is nested in another condition, raises `QueryError` before anything is sent, whatever call runs it (`to_list()`, `count()`, `exists()`, `first_or_none()`, `find_one()`, `delete()`, `to_pipeline()`). The same happens when a `Text` condition is used together with a search stage (`search()`, `vector_search()`, `rank_fusion()`), because both need the first stage. To fix it, put `Text` at the top level:

```python
# not accepted: Text inside Or
Product.find(Or(Text("cat"), Product.price < 5))
# accepted: Text beside the other conditions
Product.find(Text("cat"), Product.price < 5)
```

```python
from beanie.operators import In, Or, RegEx

await Product.find(
    Or(
        In(Product.category.name, ["Chocolate", "Candy"]),
        RegEx(Product.name, "^Tony"),
    )
).to_list()
```

**Join comparisons with `&`, `|` and `~`.** `(a) & (b)` is `And(a, b)`, `(a) | (b)` is `Or(a, b)` and `~a` is the opposite of `a`. Each comparison needs its own parentheses, because Python reads `a > 1 & b < 5` as `a > (1 & b) < 5`. `1 & b` with a field `b` raises `QueryError` (a `TypeError` too), and so does `(a > 1) & b`: the text says that each comparison needs its own parentheses.

```python
await Product.find((Product.price > 1) & (Product.price < 10)).to_list()
await Product.find(
    (Product.category.name == "Candy") | ~(Product.price < 3)
).to_list()
```

**Operators with no operand.** `Or()`, `And()` and `Nor()` with no operand, or with a `bool`, are made without an error and raise `QueryError` when the query is read: `.query` of the operator, or when the find is run. So does `Not` with no key or with two keys (a `Not` with an operand that is not a query, such as `Not(5)`, raises in the constructor): `Not` takes the condition of one field, `Not(Product.price < 10)`. `In`, `NotIn` and `All` with a text, bytes, a number or `None` raise `QueryError` in the constructor (`In` and `NotIn` refuse a dict too); a tuple, a set or a range works like a list.

**A plain dictionary.** It is passed to MongoDB as it is. Use it when you need a MongoDB feature that has no operator in Beanie. Dict filters use stored names; Mongo does not refuse, and neither does Beanie: for a field stored under an alias (`price: int = Field(alias="pr")`), `find({"price": 5})` and `find({"zzz": 5})` match no row and raise no error. Use the stored name (`find({"pr": 5})`) or write `Model.price == 5`, which uses the stored name for you.

```python
await Product.find({"price": {"$lt": 10}}).to_list()
```

**A comparison is a query, not a True or False.** `Product.price >= 5` does not answer a question, it builds a query object. Testing any comparison of a field against a value (`==`, `!=`, `<`, `<=`, `>`, `>=`) raises `QueryError`, so a chain of two comparisons is refused too, because it would keep only the second bound (comparing two fields with `==` or `!=` checks whether they name the same field; to check a field name against text, use `str(Product.name)`). These lines are mistakes:

```python
if Product.name == "Tony's":  # QueryError
    ...
if Product.name in [
    "a",
    "b",
]:  # QueryError (use str(Product.name) in ["a", "b"])
    ...
if Product.price > 5:  # QueryError
    ...
1 < Product.price < 10  # QueryError: the chain is refused
```

Pass the comparison to `find()`, use `In(Product.name, ["a", "b"])` for several values, and write a range as `(Product.price > 1) & (Product.price < 10)` or `And(...)`. A field is a `FieldRef`, not a `str`. To work with its stored path as text use `str(Product.category)`:

```python
path = str(Product.category) + ".name"   # "category.name", a plain str
```

(`Product.category + ".name"` does not give a string: it builds an aggregation expression.)

### Fields are checked when you write them

`Product.price` is a reference to the field, and Beanie checks the name at the moment you write it, not when the query runs. A typo in a path after the field is an error at the attribute, with a hint:

```python
Product.find(Product.category.nam == "Chocolate")
# UnknownFieldError: Product.category.nam: no field 'nam' in Category, did you mean 'name'?
```

A typo in the first name, `Product.pricee`, is the plain `AttributeError` that Python gives for any missing attribute of a class (`Product` is a pydantic model class, and Beanie adds no hook to its attribute lookup), so write the first name with care or let a type checker find it.

`UnknownFieldError` is a `QueryError` and an `AttributeError`, and its `.code` says what went wrong. The same references are used by `sort`, `distinct`, the aggregation helpers and `Frame`, so every place agrees on the stored path.

Longer paths follow the model:

```python
Product.category.name == "Chocolate"  # a field of an embedded model
Product.tags["color"] == "red"  # a key of a dict field
Order.cards[
    0
].number == "4111"  # a position in a list: the path is cards.0.number
```

A subscript with a text is a key of a dict, and a subscript with an integer is a position in a list. A subscript on a field that is neither raises an error. The name of a stored field can differ from the name in Python (`Field(alias=...)`): you write the Python name and the stored one is used in the query. Names that start with an underscore are not fields. The keys Beanie stores itself are reached through `Note.beanie_state.deleted_at`, `Note.beanie_state.revision_id` and `Dog.beanie_family.class_key`, for example `Note.find(Note.beanie_state.deleted_at == None)`.

A path written as text is not checked. `Product.find({"pricee": 1})` goes to MongoDB as written, and `FieldRef("a.b")` makes a reference from a text. A `FieldRef` has no methods or properties of its own, so every name after it is a field of the model, also `raw`, `count` or `title`.

A reference that you took before a second `init_beanie` call keeps the field plan of the first call; take it again after the new call. In one call, two classes with the same module and qualified name (for example two models made inside the same function) are one class for the plan.

### Which name to write: the Python name or the stored name

A field can be stored under another name (`price: int = Field(alias="pr")` is stored as `pr`), and the id is stored as `_id`. A field reference (`Product.price`, `Product.id`) always uses the stored name for you. A name that you write as a text is a different matter: each method reads it its own way, and this table says how. The columns are the Python name of an aliased field (`price`), `id`, the stored names (`pr`, `_id`) and a name the model does not have (`zzz`).

| Method | `price` | `id` | `pr` | `_id` | `zzz` |
|---|---|---|---|---|---|
| `find` | as written | refused | as written | as written | as written |
| `find_one` | as written | refused | as written | as written | as written |
| `distinct` | refused | refused | as written | as written | as written |
| `sort` | as written | refused | as written | as written | as written |
| `Frame` | refused | refused | as written | as written | refused |
| `sum` | translated | translated | as written | as written | as written |

`find` and `find_one` refer to a dict filter; `Frame` applies the same rule across `select`, `sort` and `filter`; `sum` stands for `min`, `max` and `avg`, which read the name the same way. **as written**: the name goes to MongoDB as you wrote it. If the document has no such field, you get no match, no sort and no error: `find({"price": 5})` and `find({"zzz": 5})` return no row. **translated**: Beanie turns the Python name into the stored name. **refused**: `QueryError` at once, with a hint that names the stored name (or explains that the column is unknown in `Frame`).

A dict filter uses stored names. Mongo does not refuse an unknown name, and Beanie does not either. The one exception is the key `id` (also the start of a path, `id.tenant`, and inside `$and`, `$or` and `$nor`): in a filter and in an update it raises `QueryError`, because the id is stored as `_id`, unless a field of the model is stored under the name `id` (with `with_children=True`, of the model or of a child). The pipeline of `aggregate()` is not looked at; an update is checked, also one written as a pipeline. Dict keys are not checked and not translated, on purpose: a dict can be a filter on a dict field with any key, and MongoDB does not refuse an unknown key, so Beanie does not either. This holds for the keys of a filter, of an update (`{"$set": {"price": 6}}` writes a field `price`, not `pr`) and of a raw pipeline. You are the one who knows what you mean. To have the stored name used for you, write the field: `Model.price == 5`, `Model.price` in `sort(...)`.

### Static checking of expressions

At run time `Product.price` is a `FieldRef`. A type checker reads the class
attribute as the type of the field (`Decimal`), so it cannot tell a query from
a value unless you help it. There are two ways, and you can use both:

```python
from beanie.fields import ref

ref(Product.price) > 5          # FieldRef[Decimal] in mypy and pyright
```

`ref()` returns the reference it is given; it is only there to give the
checker the type. Given a value that is not a reference (`ref(product.price)`)
it raises `UsageError`. For mypy you can also switch on the plugin, and then
`Product.price` itself is a `FieldRef[Decimal]` on the class, while
`product.price` on an object stays a `Decimal`:

```toml
[tool.mypy]
plugins = ["beanie.mypy_plugin"]
```

| Checker | `ref(Product.price)` | plain `Product.price` |
| --- | --- | --- |
| mypy | `FieldRef[Decimal]` | `FieldRef[Decimal]` with the plugin, `Decimal` without it |
| pyright | `FieldRef[Decimal]` | `Decimal` (pyright has no plugins) |
| an editor (pyright based) | the same as pyright | `Decimal` |

Beanie 3.0 has no generator of stub files; it can come later if users ask.

Several criteria in one call are combined with AND. Calling `find()` or `find_one()` again on a query adds more criteria to the same query:

```python
query = Product.find(Product.price < 10).find(Product.name == "Tony's")
```

## All documents

`find_all()` matches every document in the collection. Its options (`skip`, `limit`, `sort`, `projection_model`, and the other read options) are keyword-only, and `all()` is the same method under a second name: `Product.all(skip=10)`, `Product.all(projection_model=ProductView)`. Passing options by position raises `TypeError`.

```python
await Product.find_all(limit=10, sort="-price").to_list()
```

## Sorting, skipping and limiting

You can pass `sort`, `skip` and `limit` to the find call or chain them as methods.

```python
await (
    Product.find(Product.price > 0)
    .sort("-price")
    .skip(20)
    .limit(10)
    .to_list()
)
```

A sort key can be:

- a field name: `"price"` or `"+price"` for ascending, `"-price"` for descending;
- a field expression: `Product.price` or `-Product.price`;
- a tuple `(field, direction)` using `SortDirection`;
- a list of any of these, to sort by several fields. Earlier keys win.

```python
await Product.find().sort([Product.name, -Product.price]).to_list()
```

`sort()` needs at least one key. `sort(None)`, `sort()`, `sort([])` and `sort([None])` raise `QueryError` too, also `sort(merge=True)` with no keys. The argument `sort=None` of the find calls is not a call of `sort()`: it means "no sort given" and is fine, while `sort=[]` raises. If you build the keys in steps and the list can be empty, test it first:

```python
query = Product.find()
if keys:
    query = query.sort(keys)
```

A bad key (a tuple with a direction that is not 1 or -1, an empty name, any other kind of value) raises `QueryError` at once, when you call `sort()`, and the query is left as it was.

The name of a key is not checked against the fields of the model: a name the model does not have (`sort("nope")`) is sent as written and the server sorts by it, and a sub field of a dict (`sort("extra.k")`) works, because a sub field cannot be checked. This is on purpose: Beanie checks only what it can guarantee.

The id of a document is stored as `_id`. The text `"id"` is not turned into `_id`: `sort("id")` raises `QueryError`, and so does the key `"id"` of a dict filter or update. Write `"_id"` or `Product.id`. (If a field of your model is stored under the name `id`, the text `"id"` sorts by that field.)

### Changing the sort of a query

A field can be in the sort once. Calling `sort()` again adds keys after the earlier ones, and naming a field that is already there raises `QueryError`, also inside one call:

```python
query = Product.find().sort("-price", "name")
by_category = query.sort(
    "category.name"
)  # keys: -price, name, category.name
query.sort("-name")  # QueryError: the sort already has the field 'name'
```

There are two ways to change a sort that is already there:

- `clear_sort()` removes all keys of the sort, and the filter, skip and limit stay. Then you sort again. To change only the direction of a field, use this way:

```python
query.clear_sort().sort("price", "name")
```

- `sort(..., merge=True)` appends the keys at the end. If a field of the call is already in the sort, its old place is dropped first. The order of the keys is the priority, so the replaced field becomes the weakest key and has the new direction:

```python
query = Product.find().sort("-price", "name")
merged = query.sort(
    "category.name", merge=True
)  # -price, name, category.name
merged = merged.sort(
    "price", merge=True
)  # name, category.name, price (ascending, weakest)
```

A field named twice inside one call is still an error with `merge=True`, it is most likely a typo. The `sort=` argument of `find()` works as `sort()` without `merge`. The same rules hold in the plain read and in the read with `fetch_links=True`.

`find_one(sort=...)` follows the same rules as `sort=` of `find()`: a field named twice, the text `id`, a `None` key and an empty sort raise `QueryError` when the query is built, in the plain read and with `fetch_links=True`. The keys are read as `sort()` reads them: a text (`"-price"`), a pair `("price", -1)` or a list of them; a bare text works now (pymongo took only a list of pairs), and a dict, a direction that is not 1 or -1 (also `{"$meta": "textScore"}`) and a pair of three parts raise `QueryError`, as in `find()`. The sort goes to the database in the order of the keys. In Beanie 2.2.0 a field named twice went to the driver as it was.

`find_one(skip=...)` takes a whole number, zero or more, and a wrong one raises the `QueryError` of `skip()` at the call, as `find(skip=...)` does. `find_one` reads one document, so `find_one(limit=...)` raises `QueryError` with a hint at the call (in 2.x the limit was handed to the driver and changed nothing); to read several documents use `find(limit=...)`.

`skip` and `limit` take a whole number, zero or more. A negative number, a text, a float, `True` or a class raises `QueryError` at the call. `skip(None)`, `skip(0)`, `limit(None)` and `limit(0)` clear the value. To clear one setting by name there are `clear_skip()`, `clear_limit()`, `clear_sort()` and `clear_projection()`; each returns the query. `project(None)` is `clear_projection()`: the results are documents of the model again.

To cut a query into pages (with a total, a cursor and a `has_more`), use `paginate()`, see [Pagination](pagination.md).

## The query is a description

A query does not hold a cursor. It describes what to read, and you can run it as often as you like, like a `select` in SQL libraries. Every `async for` over a query starts a new read, and `to_list()` runs it again:

```python
query = Product.find(Product.price > 5).sort("price")
first = [product async for product in query]
second = [product async for product in query]   # the same rows again
```

A loop that you stop early (`break`) leaves nothing behind that the next loop would see.

### Chaining `find`

Call `find()` or `find_many()` on a `FindMany` query and `find_one()` on a `FindOne` query to add criteria: a `FindMany` has no `find_one()`, and a `FindOne` has no `find()` and no `find_many()`. What you do not name stays: the skip, the limit, the sort, the projection, `ignore_cache`, the link settings (`fetch_links`, `nesting_depth`, `nesting_depths_per_field`) and the scope (`with_deleted`, `with_children`). To change one, name it, and the last step that names it wins (`None` is the same as not naming it), except `sort`: a `sort` named in a later `find` adds its keys after the earlier ones, and a field that is already in the sort raises `QueryError` (see [Changing the sort of a query](#changing-the-sort-of-a-query)). To switch links off, give `fetch_links=False`:

```python
query = Product.find(fetch_links=True, ignore_cache=True)
query.find(Product.price > 5)                 # links and ignore_cache stay
query.find(Product.price > 5, fetch_links=False)   # links off
```

### A step returns a new query

A query never changes. Every step (`find`, `sort`, `skip`, `limit`, `project`, `set_session`, `update`, `upsert` and the rest) returns a **new** query and leaves the one it was called on as it was. The same holds for the update, delete and aggregation queries and for a Frame. A query can therefore be a constant of your module, shared between tasks and threads:

```python
CHEAP = Product.find(Product.price < 5).sort("price")

first = await CHEAP.limit(3).to_list()  # the three cheapest
second = await CHEAP.to_list()  # all of them: CHEAP was not limited
```

Keep the result of a step. A call whose result is thrown away does nothing:

```python
query = Product.find().sort("price")
query.limit(5)                  # does nothing: the result is dropped
query = query.limit(5)          # limited to five
```

Python cannot tell that the result was dropped, so Beanie cannot raise an error here: the line is valid and silent. Code that assigns or chains the result works as before.

What a run learns on the way (the version of the cache, the vector of a text search) lives in that run and is not kept in the query. A second run of the same query starts clean.

For a text vector search this has a price. The vector is not kept inside the query, so every run of a query with a text makes one call of the embedding model (a call that may cost money). To pay once, embed the text yourself with `resolve_query_text()` (it is `async` and returns a NEW query with the vector in it) and run that query:

```python
query = Product.find().vector_search(
    "running shoes", path="embedding", limit=3
)

await query.to_list()  # one model call
await query.to_list()  # one more model call: two runs, two calls

ready = await query.resolve_query_text()  # one model call
await ready.to_list()  # no model call
await ready.to_list()  # no model call: the vector is in `ready`
```

## Projections

A projection returns only some fields. Describe the fields with a Pydantic model and pass it as `projection_model`, or call `project()`. MongoDB sends only those fields, and you get instances of the projection model, not documents.

```python
class ProductView(BaseModel):
    name: str
    price: float


views = await Product.find(
    Product.price > 5, projection_model=ProductView
).to_list()
views = await Product.find(Product.price > 5).project(ProductView).to_list()
```

A class can name the fields that a read asks for in `Settings.projection`, a dict of stored names such as `{"name": 1}`. A read that builds that class (the document itself, or a model used as `projection_model`) asks the server for those fields only, and a field that is not in the dict holds its default. A class of an inheritance family cannot set it: `init_beanie` raises `NotSupportedError`.

## Raw documents

To read raw PyMongo dicts instead of parsed Pydantic models, call `.raw(projection=None)` on a `FindMany` or `FindOne` query. `.project()` stays strictly for typed Pydantic projection models.

`.raw()` still runs full ODM filter encoding, soft-delete scoping (`with_deleted`), inheritance `class_id` / `with_children` scoping, active database binding, and query modifiers (`sort()`, `skip()`, `limit()`, `max_time_ms`). It skips Pydantic parsing and Beanie decoding and returns plain `dict[str, Any]` straight from PyMongo:

```python title="raw_queries.py" hl_lines="2 5 8"
# Full stored documents (including extra fields not on the model)
raw_rows = (
    await Product.find(Product.price > 5).sort("-price").raw().to_list()
)  # (1)!

# Projected dicts using a MongoDB projection mapping
names = (
    await Product.find(Product.price > 5)
    .raw({"name": 1, "_id": 0})
    .to_list()
)  # (2)!

# Single raw document (or None)
raw_one = await Product.find_one(Product.name == "Tony's").raw()  # (3)!
```

1. Applies model filters, soft-delete scope, and sort, then returns raw PyMongo `dict` rows without Pydantic decoding.
2. Passes a MongoDB projection dict directly to the driver to fetch only the requested fields.
3. Works on `FindOne` too, returning `dict[str, Any] | None`.

Passing a non-mapping (such as a Pydantic model class or a string) or a mapping with non-string keys to `.raw()` raises `QueryError` with a hint.

## Handling broken stored rows

By default (`on_error=OnError.STRICT`), reading a stored row that fails model validation raises `StoredDataError` (with the Pydantic `ValidationError` as `__cause__`).

To read all valid documents and collect broken rows separately, pass `on_error=OnError.COLLECT` from `beanie.queries` to `find()`, `find_many()`, or `find_all()`:

```python title="collect_errors.py" hl_lines="3 8-10"
from beanie.queries import OnError

result = await Product.find(on_error=OnError.COLLECT).to_list()  # (1)!
for doc in result.documents:
    print(doc.name)

for err in result.errors:
    # err is a frozen RowError(id=..., error=ValidationError, hint=...)
    raw = await Product.find_one({"_id": err.id}).raw()  # (2)!
```

1. Returns a frozen `ReadResult(documents=[...], errors=[...])` instead of aborting on the first invalid document.
2. Combine `err.id` with `.raw()` to inspect or repair the raw stored document in MongoDB.

`on_error` accepts only `OnError` enum members (`OnError.STRICT` or `OnError.COLLECT`); raw strings such as `"collect"` raise `QueryError` with a hint. `OnError.COLLECT` is read via `to_list()` or `await query` (not `async for`, `first_or_none()`, `paginate()`, or `.raw()`).

## Counting and checking

| Method | Returns |
|---|---|
| `await query.count()` | The number of matching documents. |
| `await query.exists()` | `True` if at least one document matches. The skip and the limit of the query count, as in `count()`: `Product.find().skip(3).exists()` is `False` when there are three products. |
| `await query.first_or_none()` | The first matching document, or `None`. The query is not changed, so you can use it again. |
| `await query.distinct("field")` | The distinct values of the field among matching documents. |
| `await Product.count()` | The number of all documents in the collection. |
| `await Product.estimated_count()` | Fast approximate document count from collection metadata (accepts `max_time_ms` and PyMongo options). |

`count()` and `exists()` both honor the skip and the limit of the query. `estimated_count()` reads collection metadata without scanning documents and follows the active `Database` block:

```python
approx = await Product.estimated_count(max_time_ms=5000)
```

`distinct()` ignores any sort, skip and limit on the query, because MongoDB's `distinct` has no paging.

## See what a query sends

| Method | Returns |
|---|---|
| `query.to_pipeline()` | The stages that reading the rows of the query would send, as a list of dicts. Nothing is sent. |
| `await query.explain()` | What the server says about reading the rows: the dict of the server, as it is. |

```python
query = Product.find(Product.price < 10).sort("-price")

query.to_pipeline()
# [{"$match": {"price": {"$lt": 10}}},
#  {"$sort": {"price": -1}},
#  {"$project": {...}}]

plan = await query.explain()
plan["queryPlanner"]["winningPlan"]
```

A query without links and without a search stage reads with MongoDB's `find`. `to_pipeline()` then gives the pipeline that returns the same rows, with the projection of the result model at the end, and `explain()` explains the `find` itself. A query with links or a search stage reads with an `aggregate`, and both show that one. The list of `to_pipeline()` is new on every call, change it as you like.

`explain()` takes `verbosity`: `queryPlanner` (the default), `executionStats` (the query runs and the answer counts the documents it read) or `allPlansExecution`. Any other word raises `QueryError`. The driver options of the query (`collation`, `hint`, `max_time_ms`, `let`, `comment` and the others) and its session are used, as in the real read. The type of the answer is a plain `dict` in every 3.x version.

A vector search by text that is not embedded yet has no pipeline to show: `to_pipeline()` raises `QueryError`, call `await query.resolve_query_text()` first. `explain()` does that by itself.

## Options

The find methods accept these keyword arguments:

| Argument | Meaning |
|---|---|
| `session` | A pymongo session, for example to run the query inside a transaction. A query with a session does not use the [cache](cache.md). |
| `ignore_cache` | Skip the [query cache](cache.md) for this query. |
| `fetch_links` | Load linked documents in the same query. See [Relations](relations.md). |
| `nesting_depth`, `nesting_depths_per_field` | How deep to load links. See [Relations](relations.md). |
| `with_children` | Include documents of child classes. See [Inheritance](inheritance.md). |
| `with_deleted` | Include the rows marked deleted (a model with soft delete). |
| `on_error` | How `find()`, `find_many()`, and `find_all()` handle stored rows that fail model validation: `OnError.STRICT` (default) raises `StoredDataError`; `OnError.COLLECT` returns a `ReadResult(documents, errors)` with `RowError` entries. |
| any other keyword | A driver option such as `collation`, `hint` or `max_time_ms`. [Options of a query](query-options.md) says where each one goes for every call. |

`aggregate()` and `frame()` of a query take its options, and an `update`, an `upsert` or a `delete` refuses the options that have no sense for a write. Which option goes where, and which one wins when the query and the call both name it, is on the page [Options of a query](query-options.md).

Every find call takes the same list: `Model.find()`, `find_one()`, `find_many()`, `find_all()` and the same steps of a query chain (`find()` and `find_many()` of a `FindMany`, `find_one()` of a `FindOne`), and `distinct()` and `aggregate()` of a chain take `with_deleted` and `with_children`; `Model.get()` takes `ReadOptions`, and `Model.aggregate()`, `sum()`, `avg()`, `min()`, `max()` and `distinct()` take the smaller lists `ScopedAggregateOptions` and `ScopedDistinctOptions` (`session`, the scope, `ignore_cache` where it has a sense, and the driver arguments), so a type checker refuses `fetch_links` there. `Model.search()`, `vector_search()` and `find_similar()` take `ScopeOptions` (`session`, `with_children`, `with_deleted`) besides their own arguments (`limit`, `num_candidates`, `path`, `index`); `rank_fusion()` keeps `session` and `with_deleted` as named arguments, because its other keyword names are the names of the searches. The list is the typed dictionary `FindOptions` (public in `beanie.queries`; `FindOneOptions` omits `limit` and `on_error`, both refused by `find_one()`; `ReadOptions` omits `skip`, `limit`, `sort`, and `on_error`, which `find_all()` takes as explicit keyword arguments), so an editor completes the names and a type checker finds a wrong one.

`find_all()` takes `fetch_links`. `get()` takes `session`, `ignore_cache`, `fetch_links`, `with_children`, `with_deleted`, the nesting options and pymongo keywords.

## What to do next

- Change or remove what you found: [Updating](update.md) and [Deleting](delete.md). Both can start from a find query.
- Build grouped results and joins: [Aggregation](aggregate.md) and [Frame](../frame/index.md).
