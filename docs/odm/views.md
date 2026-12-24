# Views

A view is a read-only collection that MongoDB calculates from another collection with an aggregation pipeline. You query it like a normal collection, and it always shows the current data of its source.

Use a view when you often need the same filtered or reshaped data, for example only cheap products with the price in cents.

## Define a view

Inherit from `View`. Declare the fields that the pipeline returns, and set `source` and `pipeline` in `beanie_config = ViewConfig(...)` (the legacy inner `class Settings:` still works in 3.0 with a `DeprecationWarning`):

```python
from beanie import Document, View, ViewConfig


class Product(Document):
    name: str
    price: float


class CheapProduct(View):
    name: str
    price_cents: int

    beanie_config = ViewConfig(
        source=Product,
        name="cheap_products",
        pipeline=[
            {"$match": {"price": {"$lt": 10}}},
            {
                "$project": {
                    "name": 1,
                    "price_cents": {
                        "$toInt": {"$multiply": ["$price", 100]}
                    },
                }
            },
        ],
    )
```

| Setting | Meaning |
|---|---|
| `source` | The document class the view reads from. You can also give the collection name as a string, such as `"Product"`. |
| `pipeline` | The list of aggregation stages. |
| `name` | The name of the view in the database. Without it, Beanie uses the class name. |

## Initialize

Put the view in `document_models`, after or together with its source:

```python
await init_beanie(
    database=client.shop,
    document_models=[Product, CheapProduct],
)
```

Beanie creates the view in the database if it does not exist yet.

## Query a view

Views support the read methods: `find()`, `find_one()`, `find_all()`, `count()`, `aggregate()`, `distinct()`, `sum()`, `avg()`, `min()` and `max()`. There is no `get()`.

```python
await Product(name="Milka", price=5.5).insert()
await Product(name="Steak", price=20.0).insert()

await CheapProduct.find().to_list()
# [CheapProduct(name="Milka", price_cents=550)]

await CheapProduct.find(CheapProduct.price_cents > 400).to_list()

await CheapProduct.find().sort("name").to_list()

await CheapProduct.count()   # 1

await CheapProduct.aggregate(
    [{"$group": {"_id": None, "n": {"$sum": 1}}}]
).to_list()
# [{"_id": None, "n": 1}]
```

The view follows its source. A product that you insert afterwards shows up in the next query.

## You cannot write to a view

A view has no `insert()`, `save()`, `update()` or `delete()`. If you write to it with pymongo, MongoDB raises `WriteError`. Change the source collection instead.

## Change the pipeline

MongoDB stores the view, with its `source` and `pipeline`, in the database. Beanie creates a view once. At every start it compares the stored view with the one your class declares.

Say you changed the pipeline of `CheapProduct` from `price < 10` to `price < 20` and restart the application. The stored view is still the old one, so by default `init_beanie` stops with `ViewChangedError` and tells what differs:

```
ViewChangedError: CheapProduct: the view 'cheap_products' is not as declared (pipeline: stored [{'$match': {'price': {'$lt': 10}}}], declared [{'$match': {'price': {'$lt': 20}}}]). Start with init_beanie(..., on_view_change=ViewChange.RECREATE) to build it again, or on_view_change=ViewChange.WARN to go on with the old one.
```

`on_view_change` chooses what happens:

| Value | What Beanie does when the stored view differs |
|---|---|
| `ViewChange.RAISE` (default) | Raises `ViewChangedError`. Nothing is changed in the database. |
| `ViewChange.RECREATE` | Drops the view and creates it again from your class. |
| `ViewChange.WARN` | Logs a warning (logger `beanie._odm.utils.init.view`) and keeps using the old view. |

`ViewChange` is a text enum, so the spellings `"raise"`, `"recreate"` and `"warn"` still work.

```python
from beanie.documents import ViewChange

await init_beanie(
    database=client.shop,
    document_models=[Product, CheapProduct],
    on_view_change=ViewChange.RECREATE,     # once, after you changed a view
)
```

Be careful with `ViewChange.RECREATE` in a deployment where old and new versions of your application run at the same time: each of them would build its own definition. Recreate once, in a deploy step, and leave the default for the application itself.

If a plain collection (not a view) already has the name of the view, Beanie raises `ViewChangedError` in every mode. It never drops a plain collection.

A view name that another model of the same `init_beanie` call already uses raises `InitError` before anything is done in the database: a document and a view cannot have one name, and two views with one name must have the same `source` and `pipeline`. Give one of them another `Settings.name`.

`recreate_views=True` is the old name of `ViewChange.RECREATE`. It still works and gives a `DeprecationWarning`. Giving it together with another `on_view_change` than `RECREATE` is refused with `InitError`.

## Links in a view

A view can keep a [link](relations.md) field of its source. Load it with `fetch_links=True`, as with a normal document.

```python
class Owner(Document):
    name: str


class Product(Document):
    name: str
    owner: Link[Owner]


class ProductOwner(View):
    name: str
    owner: Link[Owner]

    beanie_config = ViewConfig(
        source=Product,
        name="product_owner",
        pipeline=[{"$project": {"name": 1, "owner": 1}}],
    )


item = (await ProductOwner.find(fetch_links=True).to_list())[0]
item.owner.name   # the owner document, not a Link
```

## Limits

- `fast_start=True` does not work with views and raises `NotSupportedError`, see [Initialization](init.md).
- A native `uuid.UUID` in the pipeline needs a client with a `uuidRepresentation`: `AsyncMongoClient(url, uuidRepresentation="standard")`, or write the value as `bson.Binary.from_uuid(value)`. Without one `init_beanie` raises `InitError` with this hint (the driver does not accept the value; the check goes when it does).
