# Several databases

By default every document class uses the one database you gave to `init_beanie()`. Sometimes the same classes must work with another database: a database for each customer, a replica for reading, a copy for staging, or a move of data from one server to another.

Choose the database with a `Database` handle (`from beanie import Database` or `Model.beanie_model.database(...)`). The same classes work in the block, and your code in the block does not change. Enter and leave a block in the same task: a block entered in one task and left in another raises `UsageError`. In a test, wrap the test body in `async with db:`; do not enter it before the `yield` of an async fixture, because the fixture and the test run in different tasks.

=== "Dynamic tenant databases (add_database)"

    ```python title="tenants.py" hl_lines="5-7 9"
    from beanie import Database, init_beanie
    from beanie.database import add_database

    await init_beanie(database=client.main, document_models=[Product, Order])
    customer_a = await add_database(
        client.customer_a, name="customer_a", document_models=[Product, Order]
    )  # (1)!

    async with customer_a:  # (2)!
        await Product(name="Milka", price=3).insert()
        products = await Product.find(Product.price < 5).to_list()
    ```

    1. Prepares indexes, views, and time series collections on `client.customer_a` once and registers it under the alias `"customer_a"`.
    2. Routes all model queries and writes in this task to `customer_a` without changing any model calls.

=== "Fixed databases (init_beanie)"

    ```python title="regions.py" hl_lines="3-7 9"
    from beanie import init_beanie

    await init_beanie(
        database=client.main,
        databases={"eu": client.shop_eu, "us": client.shop_us},  # (1)!
        document_models=[Product, Order],
    )

    async with Product.beanie_model.database("eu"):  # (2)!
        products = await Product.find(Product.price < 5).to_list()
    ```

    1. Prepares every named database at startup.
    2. Looks up the prepared `Database` handle by name directly from the model.

You can also look up any prepared database by name from a model with `Product.beanie_model.database("customer_a")`, inspect all prepared handles via `Product.beanie_model.databases`, or run async database commands (`await customer_a.ping()`, `await customer_a.server_info()`, `await customer_a.collections()`, `await customer_a.privileges()`). Access the underlying PyMongo `AsyncDatabase` via `customer_a.raw`.

Inside the block every insert, find, update, delete, aggregation and bulk write goes to `customer_a`. Outside it, the classes use `main` as before. Entering a block does no I/O.

## Add a database

A database that Beanie has not seen has none of the indexes, views or time series collections of your models. `add_database()` creates them.

```python
await add_database(client.customer_a, document_models=[Product, Order])
```

Call it once for every database you use, for example when a new customer is created. You always name the models, as in `init_beanie()`: `document_models` is required and there is no guessing them from earlier calls. It does not change the database the classes use by default. It accepts `name` (an optional alias for `Model.beanie_model.database(name)`), the index options (`allow_index_dropping`, `skip_indexes`, `skip_search_indexes`, `wait_for_search_indexes`, `search_index_poll_interval`, `search_index_timeout`), `on_view_change` for views (and the deprecated alias `recreate_views`), and `manage_schema` for the [collection schema](collection-schema.md).

### The databases of a class

A class has no database of its own. It has a list of databases it is ready for: the one you gave to `init_beanie()`, the ones of `databases=` and `connection_strings=`, and the ones you added with `add_database()`. Every `init_beanie()` call adds its database to the list of its classes, and the last one sets the default database; the earlier ones stay known. A block of a database that is not on the list is refused, with a hint:

```python
async with Database(client.new_customer):  # not prepared
    await Product.find().to_list()
# DatabaseMismatchError: Product is not prepared for database 'new_customer'.
# Call `await add_database(db, document_models=[...])` for it once ...
```

For a fixed set of databases, give them to `init_beanie()` as a mapping of alias names or as a sequence:

```python
await init_beanie(
    database=client.main,
    databases={
        "customer_a": client.customer_a,
        "customer_b": client.customer_b,
    },
    document_models=[Product, Order],
)
```

If you want Beanie to make the clients for the extra databases, give connection strings instead. Each string must contain the database name. `init_beanie()` returns an `InitResult`, and its `close()` closes every client Beanie made:

```python
beanie = await init_beanie(
    connection_string="mongodb://localhost:27017/main",
    connection_strings=[
        "mongodb://localhost:27017/customer_a",
        "mongodb://replica.example:27017/customer_b",
    ],
    document_models=[Product, Order],
)

beanie.databases   # [main, customer_a, customer_b]
async with Database(beanie.databases[1]):
    ...
await beanie.close()
```

You can mix `databases=` and `connection_strings=`. The databases you gave stay yours and are not closed.

## The database and the collection of a class

`Product.beanie_model.database()` returns the active `Database` handle (and `Product.beanie_model.database("eu")` returns a named handle). `Product.get_pymongo_database()` gives the pymongo database the class uses now, and `Product.get_pymongo_collection()` gives its collection. Use them for a call that Beanie does not cover, a raw pymongo command for example. Both follow active `Database` blocks: the argument beats the block, and the block beats the default database.

```python
Product.get_pymongo_database()  # the default database: main
async with Database(client.customer_a):
    Product.get_pymongo_database()  # customer_a
    Product.get_pymongo_collection()  # the collection in customer_a
    Product.get_pymongo_database(
        client.main
    )  # the argument beats the block: main
```

The old `get_settings().pymongo_db` and `get_settings().pymongo_collection` (or `Model.beanie_model.settings.pymongo_db`) still work and stay on the database of `init_beanie()`: they do not follow a block. Each one gives a `DeprecationWarning` that names the replacement, for example `"pymongo_db is deprecated, use Model.beanie_model.pymongo_database(). It will be removed in a future release."`.

## A database for each customer

Wrap the code of a request in a block. In FastAPI, a dependency does it:

```python
async def customer_database(request: Request):
    database = client[request.headers["x-customer"]]
    async with Database(database):
        yield

@app.get("/products", dependencies=[Depends(customer_database)])
async def products():
    return await Product.find().to_list()
```

The block follows the code into tasks you start in it (`asyncio.create_task`), and two requests at the same time do not mix their databases.

Outside a block, a call goes to the default database: the one given to the last `init_beanie()`. Nothing warns you when you forget the block, the query runs there. If that is dangerous for your application (for example every customer has a database and there is no "main" one), do not keep customer data in the database you give to `init_beanie()`.

```python
await init_beanie(database=client.main, document_models=[Product])

await Product.find().to_list()        # no block: reads client.main
async with Database(client.customer_a):
    await Product.find().to_list()    # block: reads customer_a
```

## What works with several databases

Application models (`Document`) support `Database` blocks, `add_database()`, and `databases=`.

Product batteries (`Auth`, `MFA`, `Accounts`, the admin panel, the MCP server, and the queue) stay pinned to a single database: the database their models were initialized with, or the explicit `database=` argument passed to `Auth(..., database=...)`, `MFA(..., database=...)`, or `Accounts(database, ...)`. An active `Database` block does not redirect battery reads or writes, so sessions, tokens, logouts, and second-factor checks always hit their pinned database even while request code operates on a tenant database.

## What remembers which database

- **A query** remembers the database of the block it is made in, wherever it is awaited. A `BulkWriter` does the same: it takes the database when it is made (a block, else the default database) and keeps it, see [Insert](insert.md).
  ```python
  async with Database(customer_a):
      query = Product.find(Product.price > 10)

  await query.to_list()          # still customer_a
  ```
- **A loaded document** remembers the database it came from. `save()`, `delete()`, `set()` and the other writes go back to it, wherever you call them. Its links read that database too: `fetch_all_links()`, `fetch_link()` and `link.fetch()` of a document loaded in `Database(customer_a)` read `customer_a` also after the block ended.
  ```python
  async with Database(customer_a):
      product = await Product.find_one(Product.name == "Milka")

  product.price = 4
  await product.save()           # written to customer_a
  ```
- **A new document** takes the database of the block that inserts it, and remembers it from then on. Queued on a `BulkWriter`, it takes the database of the writer.

A `BulkWriter` refuses an operation, with `DatabaseMismatchError`, when its query or loaded document remembers another database than the writer, or when the database of the writer is not on the list of the class. Make one writer for each database.

To save a document in a block of another database than the one it came from, Beanie raises `DatabaseMismatchError`, because the code most likely wanted to copy it and would write it back instead. To copy, build a new document in the block:

```python
async with Database(customer_b):
    await Product(**product.model_dump(exclude={"id"})).insert()
```

Blocks nest. When the inner block ends, the outer database is back.

### Hooks and several databases

A document remembers its database and its writes go back to it. A hook (`before_event`, `after_event`) does **not** inherit that database. The code of a hook runs where the code that called the write runs: in the `Database` block of the caller, or in the default database when there is no block. This holds for the hook of a linked document that a cascade (`link_rule=WriteRules.WRITE`, `DeleteRules.DELETE_LINKS`, `RestoreRules.RESTORE_LINKS`) reaches too: its row goes to the database of the owner, its hook runs where the caller is. A hook that needs the database of its document asks the document for it, with `remembered_database()`, and opens a block:

```python title="hooks_multidb.py" hl_lines="15-17 20-23"
from beanie import Database, Document, init_beanie
from beanie.actions import Save, after_event
from beanie.database import add_database


class AuditLog(Document):
    note: str = ""


class Product(Document):
    name: str = ""

    @after_event(Save)
    async def audit_where_the_caller_is(self):
        await AuditLog(note="caller " + self.name).insert()  # (1)!

    @after_event(Save)
    async def audit_where_the_product_is(self):
        async with Database(self.remembered_database()):  # (2)!
            await AuditLog(note="product " + self.name).insert()


await init_beanie(database=client.main, document_models=[Product, AuditLog])
await add_database(client.customer_a, document_models=[Product, AuditLog])

async with Database(client.customer_a):
    product = await Product(name="Milka").insert()

product.name = "Lindt"
await product.save()    # the product is written to customer_a
                        # "caller Lindt" is written to main (no block here)
                        # "product Lindt" is written to customer_a
```

1. No `Database` block in this hook: the audit row goes to whichever database is active at the call site (`main` here).
2. `self.remembered_database()` returns the database the document was loaded from or inserted into (`customer_a`), so entering a `Database(...)` block writes the audit row alongside the document.

`remembered_database()` is `None` for a document that was never saved, and `Database(None)` raises `InitError`. A hook of a document that is already stored is not affected. A hook of a new document gets `None`, in `before_event` and also in `after_event`, because the document remembers its database only after the whole insert or save has finished. Such a hook must check for `None` or stay in the block it is in.

This is a rare case: it matters for applications with a database for each customer. A hook that does not touch another model needs nothing.

### Links and several databases

A link is read from the database of the document that holds it, not from the database of the block you are in. A document loaded from `customer_a` reads its `Tag` from `customer_a`, also inside a `Database(customer_b)` block and also outside any block. It is not an error, and nothing is read from `customer_b`:

```python
async with Database(customer_a):
    note = await Note.find_one(
        Note.title == "Hello"
    )  # the note and its tag live in customer_a

async with Database(customer_b):
    await note.fetch_all_links()
    note.tag.name  # "from a": read from customer_a, the database of the note
```

`link.fetch()`, `fetch_link()`, `fetch_all_links()` and `Link.fetch_list()` all follow this rule, and the target they return remembers the same database, so a write to it goes to `customer_a` too. The target must be in the database of the document: links do not cross databases (see [Data that all customers share](#data-that-all-customers-share)). A new document that was never saved has no database yet and follows the block, as the other calls do.

### Is it the same database?

`==` compares the data of two documents, not the database they came from. Two documents with the same data and the same id are equal, also when one was loaded from `customer_a` and the other from `customer_b`. To ask about the database, call `is_same_database()`:

```python
async with Database(customer_a):
    a = await Product.find_one(Product.name == "Milka")
async with Database(customer_b):
    b = await Product.find_one(Product.name == "Milka")

a == b                    # True, same data
a.is_same_database(b)     # False, two databases
```

The method is on documents and on queries (find, update, delete, aggregate), and takes one argument: another document or another query, in any mix. It does not talk to the server and is not async. Two objects are in the same database when they use the same client and the same database name. Two clients made separately for the same address and the same name count as one database. The same name on another server does not. The options of a database object (`write_concern`, `read_preference`) are not part of its identity: `db.with_options(write_concern=...)` is the same database, and it has the same [cache](cache.md) scope, so a write through one clears what the other reads.

A document that was never saved, or that was unpickled, has no remembered database, so it counts as using the default database of its class. A copy (`copy.deepcopy`, `model_copy(deep=True)`, `clone()` of a query) shares the database of its original. An update or a delete made from a find query has the database of that find query.

Anything else as the argument (None, a text, a database object) is a Beanie error that says what is accepted.

## Links across databases

MongoDB `$lookup` cannot join across databases, and Beanie refuses a `DBRef` or ready `Link` whose `database` attribute names another database than the target class's active database. A loaded document reads its links from its own remembered database (see [Links and several databases](#links-and-several-databases)), whereas a standalone `Link(ref, Target).fetch()` (or a new, unsaved document) reads from the target class's active database (active `Database` block, or the default database), and `DBRef`/`Link` validation checks `ref.database` against that active database of the target class.

Passing a cross-database `DBRef` or `Link` when constructing a model raises `ValidationError` wrapping a `ModelError` with a hint; reading a stored document that already holds such a `DBRef` raises `StoredDataError` with that `ValidationError` as `__cause__`:

```text
ModelError: Reference <id> names the database 'customer_b', but Room lives in 'main'.
Hint: A link reads from the database of its target class: leave the database out of the reference, or use the database of the class.
```

To work with linked documents in another database, leave the database out of the reference and enter a `Database` block for the target database:

```python
from bson import DBRef

from beanie.database import add_database
from beanie.fields import Link

customer_b = await add_database(
    client.customer_b, document_models=[Room, Guest]
)

async with customer_b:
    room = await Room(label="B1").insert()
    guest = await Guest(name="Bob", room=room).insert()
    loaded = await Guest.get(guest.id, fetch_links=True)

# To reference a document in customer_b from another database without embedding
# the database name in DBRef, store a plain reference (or id) and fetch inside
# the target Database block:
plain_ref = DBRef(Room.get_pymongo_collection().name, room.id)
async with customer_b:
    target = await Link(plain_ref, Room).fetch()
```

**Migrating from 2.x (breaking change):** Beanie 2.2.0 accepted a `DBRef("coll", id, "otherdb")` without error and silently ignored its database when fetching. In 3.0 such references are refused on construction (`ModelError` inside `ValidationError`) and on read (`StoredDataError`). Leave the database out of stored `DBRef` values or read them inside a `Database` block for that database. See the [Changelog](../project/changelog.md) and [Migrating from 2.x](../project/migrating-from-2x.md).

## Data that all customers share

Links never cross databases. MongoDB can follow a link (`$lookup`) only inside one database, so a link is read from the database of the document that holds it (see [Links and several databases](#links-and-several-databases)) and `fetch_links` looks for the target in the database of the block. Keep the classes you link together in one database.

For data in another database, for example the price plans in `main`, read it by id in a nested block:

```python
async with Database(customer_a):
    order = await Order.find_one()
    async with Database(client.main):
        plan = await Plan.get(
            order.plan_id
        )  # the id is a plain field of the order
```

## Move data between databases

Read in one block, write in another:

```python
async with Database(old):
    items = await Product.find_all().to_list()

async with Database(new):
    await Product.insert_many(
        [Product(**item.model_dump(exclude={"id"})) for item in items]
    )
```

## Cache

The [query cache](cache.md) keeps the databases apart: its scope is the name of the database and of the collection (`customer_a.products`). A write in one database clears only that database, and only the cache of the classes that work in it: a class set up for another database is not told, even when its collection has the same name. A replica with the same database name as the primary shares the scope with it, so a write to the primary also clears what the replica reads.

If two environments with the same database name share one cache server, give each its own server or `namespace`.

## What a document remembers

A document keeps the database it was loaded from or inserted into in a `DatabaseRef` (`beanie.database.DatabaseRef`); `remember_loaded_from` of a document takes one. A copy of a document shares the same `DatabaseRef`, because a database cannot be copied. `beanie.database.ServerInfo` holds what `init_beanie()` and `Database.server_info()` read from the server: the major version and the names of the collections; `InitResult` takes one. `beanie.database.Privileges` holds what `Database.privileges()` reads from `connectionStatus`.

## Limits

- A session belongs to one client. Use a session only with the database of its own client.
- Links do not cross databases (see above).
- The Atlas Search and vector indexes are created by `add_database()` too, and they take time to build in each database.

## Errors

| Error | When |
|---|---|
| `DatabaseMismatchError` | A document was saved in a block of another database than the one it came from; a block names a database the class is not prepared for; a `BulkWriter` got an operation of another database. |
