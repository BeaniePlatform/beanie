# Initialization

`init_beanie()` connects your document classes to a database. Call it once, when your program starts, before you use any document class.

```python
from pymongo import AsyncMongoClient

from beanie import init_beanie


async def start():
    client = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(
        database=client.shop, document_models=[Product, Category]
    )
```

It is an async function, so call it from async code. For example, in a FastAPI app, call it in the lifespan function.

## What it does

- Sets the database and the collection for each class.
- Creates the indexes you declared, and creates a view or time series collection when a class asks for one.
- Prepares links, inheritance and actions.

## Choose the database

Pass one of these:

- `database`: a pymongo database object, as in the example above.
- `connection_string` (by name only): a MongoDB connection string. Beanie makes the client for you. The string must contain the database name, for example `mongodb://localhost:27017/shop`.

The two data go by position: `init_beanie(db, [Note])`. Everything else, `connection_string` too, goes by name: `init_beanie(connection_string="mongodb://localhost:27017/shop", document_models=[Note])`. The 2.x form `init_beanie(db, None, [Note])` raises `TypeError`, and a connection string in the second place raises `InitError` that says to use `connection_string=`.

=== "AsyncMongoClient"

    ```python
    from pymongo import AsyncMongoClient

    from beanie import init_beanie

    client = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(database=client.shop, document_models=[Product])
    ```

=== "connection_string"

    ```python
    from beanie import init_beanie

    await init_beanie(
        connection_string="mongodb://localhost:27017/shop",
        document_models=[Product],
    )
    ```

If you pass neither, or both, you get an `InitError`. If the connection string has no database name, you get an `InitError` too, with the hint to put the name after the host (`mongodb://localhost:27017/shop`).

## What init_beanie returns

`init_beanie()` returns an `InitResult`. You can ignore it, or keep it to reach what Beanie made and to close the clients Beanie made.

```python
beanie = await init_beanie(
    connection_string="mongodb://localhost:27017/shop",
    document_models=[Product],
)

beanie.database  # the main database, the one the models use by default
beanie.client  # the client of the main database
beanie.databases  # every prepared database, the main one first, each one once
beanie.document_models  # the initialised model classes
beanie.server_info  # what init read from the server, see below

await beanie.close()  # closes the clients Beanie made
```

`server_info` has three attributes: `version` (the version text of the server, for example `"8.0.3"`), `database_major_version` (the major number, `8`; `-1` with `fast_start=True`, which does not ask the server) and `existing_collections` (the collection names that were in the database when `init_beanie` started).

`close()` closes only clients that Beanie made itself, that is the ones from `connection_string` and `connection_strings`. A client you gave with `database=` or `databases=` is yours, and you close it as before. Calling `close()` twice is fine.

`close()` also releases the classes of its result: they are "not set up" again, as before `init_beanie`, and a class used after that raises `CollectionNotInitializedError` with the hint to call `init_beanie`. The process forgets the databases those classes were used with too: after a new `init_beanie` for the same classes, for a database that only the closed result knew, a block `Database(other)` raises `DatabaseMismatchError`. A class that a later `init_beanie` set up again is left alone, because a class has one binding at a time. A test can raise a set of classes and drop it:

```python
async with await init_beanie(database=db, document_models=[Cat]):
    await Cat(name="Tom").insert()

await (
    Cat.find().to_list()
)  # CollectionNotInitializedError: Cat is not set up
```

A class that a later `init_beanie()` set up again belongs to that later result: closing the earlier result leaves it alone. A forget that fails does not stop the close or the other forgets: Beanie logs a warning on the logger `beanie.init` (it names the state, the number of classes and the type of the error, and no values) and goes on.

`InitResult` is an async context manager, so a script can close its clients at the end:

```python
async with await init_beanie(
    connection_string="mongodb://localhost:27017/shop",
    document_models=[Product],
) as beanie:
    await Product(name="Milka").insert()
```

There is no global registry of clients. The result is the only place that holds them, and you decide how long it lives.

## Choose the models

`document_models` is a list. Each item is one of:

- a `Document` class,
- a `View` class,
- a string with the dotted path to a class, such as `"myapp.models.Product"`. Use it to avoid circular imports. A path without a dot, with a module that cannot be imported, or with a class that the module does not have, raises `InitError` with a hint (the import error is its cause). `add_database()` reads its paths the same way.

An empty list is refused with an `InitError` (the hint says to pass the classes the database is for), as `add_database()` refuses it. An item that is not a class of Beanie, or a dotted path that leads to something that is not, raises `InitError` with one text and a hint.

Every class you use must be in the list, including the targets of links. If you use a class that is not in the list, you get `CollectionNotInitializedError`.

The error comes at the first call that needs the collection or the settings, such as `insert()`, `save()` or `find_all()`. In Beanie 2.2.0 even creating an object raised `CollectionWasNotInitialized` before `init_beanie`. Now creating an object, `model_validate()` and `model_dump()` work before `init_beanie` for a class without links, so a missing class shows up on the first database call, not on the line that builds the object. A class with `Link` or `BackLink` fields needs `init_beanie` before an object of it is made, because before init it knows no link fields, so a link list would stay a plain list and a back link would not be filled: `Owner(cat=None)` before `init_beanie` raises pydantic's `ValidationError`, and the Beanie error is in `.errors()[0]["ctx"]["error"]`: an `InitError` with the hint "Call init_beanie with Owner in document_models first, then make the object."

## Several databases

To use the same classes with more than one database, see [Several databases](multiple-databases.md). `databases=[...]` prepares more databases at start (indexes, views, time series). A database that is given twice (the main one again, or one extra database two times) is prepared once and listed once in `InitResult.databases`.

## Stored key names

`v2_compatibility=True` keeps the keys that Beanie stores next to the fields (`revision_id` and `deleted_at` in the row) under their 2.x names. It changes only these stored names, nothing else of 3.0, and a key name set in a class `Settings` beats the flag. See [Revision](revision.md) and [Soft delete](soft-delete.md).

## Keys of encrypted fields

`keys=Keys(root=secret_bytes)` is the root the keys of the encrypted fields are made from. It is needed when a model has an encrypted field: the call proves that the fields really are encrypted and that a stored value can be read with these keys. See [Encryption](encryption.md).

## Indexes

By default Beanie creates the indexes of your models and leaves other indexes alone. If you remove an index from a model, it stays in the database.

| Argument | Meaning |
|---|---|
| `allow_index_dropping=True` | Drop the indexes that are in the database but not in the model. |
| `skip_indexes=True` | Do not create or drop regular indexes at all. Use it when you manage indexes yourself. |
| `skip_search_indexes=True` | The same for Atlas Search indexes, including the wait below. |

## Collection schema

`manage_schema=True` writes a `$jsonSchema` validator for the collection of each model (level moderate, action error). It is off by default, and a class can set `Settings.manage_schema` to beat the argument. See [Collection schema](collection-schema.md).

## Views

If a view in the database is not the one your class declares, `init_beanie` raises `ViewChangedError`. `on_view_change=ViewChange.RECREATE` (`from beanie.documents import ViewChange`) builds it again and `on_view_change=ViewChange.WARN` only logs a warning. `recreate_views=True` is the old name of `ViewChange.RECREATE`: it works and gives a `DeprecationWarning` (a plain collection with a view name raises `ViewChangedError` and is never dropped). See [Views](views.md#change-the-pipeline).

A call of `init_beanie` that fails (a changed view, an error of a class, a failing extra database) leaves no half-configured class: the classes it set up, the view that failed among them, are put back as they were before the call, and a client that `init_beanie` made from `connection_string` is closed after that. The process forgets the databases those classes were used with too, as `close()` does. A class that an earlier `init_beanie` still holds keeps its state: its databases stay as that call left them, so the main database of the failed call is not known to it afterwards.

## Checks of your models

`init_beanie` refuses a model that it cannot work with, and each message names the class and the field and tells the fix. The list is on the page [Init errors and best practices](best-practices.md). One argument belongs here: `ignore_hidden_marker=True` leaves `json_schema_extra={"hidden": True}` alone as a plain schema key (without it the marker is refused, see the page).

## Search indexes

Atlas Search and vector indexes take time to build. Pass `wait_for_search_indexes=True` to wait until all of them can be queried. The wait checks every `search_index_poll_interval` seconds (default 2) and raises `SearchIndexTimeoutError` after `search_index_timeout` seconds (default 300). See [Search](atlas-search.md).

## Fast start

`fast_start=True` is for serverless functions that must start quickly. It registers the classes in memory and makes no calls to the server at all, so it also skips all indexes and does not check the version of the server. Create indexes and collections in another step, for example at deploy time.

```python
await init_beanie(
    database=client.shop, document_models=[Product], fast_start=True
)
```

`fast_start=True` together with `databases=` or `connection_strings=` raises `InitError`: those databases are read and get their indexes, which is a call to the server. Prepare them in another step with `add_database()`.

It works even when the server is not reachable yet. It does not support `View` classes or documents with a `timeseries` setting, and raises `NotSupportedError` for them.

## Model configuration (`beanie_config`)

Configure a `Document` class with `beanie_config = DocumentConfig(...)` (and a `View` with `beanie_config = ViewConfig(...)`) for full IDE autocomplete and static type checking:

```python
from beanie import Document, DocumentConfig


class Product(Document):
    name: str
    price: float

    beanie_config = DocumentConfig(
        name="products",
        use_state_management=True,
    )
```

`DocumentConfig` and `ViewConfig` are frozen Pydantic models (`extra="forbid"`), so mistyped option names fail immediately on class definition. Defining both `beanie_config` and an inner `class Settings:` on the same class raises `ModelError`.

The legacy inner `class Settings:` still works in Beanie 3.0 with a `DeprecationWarning`.

## Typos in Settings

For models still using the deprecated inner `class Settings:`, `init_beanie` checks every attribute name. A name it has no setting for raises `ModelError` and says what you may have meant:

```python
class Product(Document):
    class Settings:
        use_state_managment = True   # typo
```

```
ModelError: Product.Settings has attributes Beanie does not know: 'use_state_managment'; did you mean 'use_state_management'? ...
```

Names that start with an underscore are not checked. If you keep attributes of your own in `Settings` (a constant, a mixin), turn the check off:

```python
await init_beanie(
    database=client.shop, document_models=[Product], strict_settings=False
)
```

With `strict_settings=False` an unknown name is ignored, as before.

## `custom_init`: a hook for one class

A `Document` or a `View` can have an async classmethod `custom_init`. `init_beanie` awaits it once per call, after the class is set up (its collection, indexes and settings are ready):

```python
class User(Document):
    @classmethod
    async def custom_init(cls) -> None:
        await cls.find_one(
            cls.role == "root"
        )  # for example: warm something up
```

The default does nothing. Anything else with this name (a plain `def`, a method that is not a classmethod, a static method) raises `ModelError` at init: `custom_init must be an async classmethod: async def custom_init(cls)`. A parent class that is not in the list counts as listed: it is set up on the way, and its `custom_init` is awaited too, once, before the one of its child. `init_beanie([Child])` with `class Child(Parent)` awaits `Parent.custom_init()` and then `Child.custom_init()`; a parent that is also in the list runs once.

## Errors

| Error | When |
|---|---|
| `InitError` | No `database` and no `connection_string`, or both; the connection string has no database name; `document_models` is missing, empty or has an item that is no model. |
| `ServerSelectionTimeoutError` (pymongo) | The server cannot be reached and `fast_start` is off. |
| `CollectionNotInitializedError` | You used a document class that was not in `document_models`. |
| `ModelError` | Invalid model definition: unknown `Settings` keys (see [Typos in Settings](#typos-in-settings)), `id: Any` or multi-type `id`, `json_schema_extra={"hidden": True}`, nested `Link`/`BackLink` in a `BaseModel`, `Field(exclude_if=...)`, removed inner `class Collection`, or invalid `custom_init`. |
| `ViewChangedError` | A stored view differs from the class definition (under default `on_view_change=ViewChange.RAISE`) or a plain collection already has the view's name. |
| `NotSupportedError` | `fast_start` with a view or a time series document. |
| `MongoDBVersionError` | The server is older than MongoDB 6.0. The message has the version of the server. `add_database()` and every database of `connection_strings` are checked the same way. |
| `SearchIndexTimeoutError` | A search index was not ready in time. |
