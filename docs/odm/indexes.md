# Indexes

An index makes queries on a field faster and can enforce rules, such as unique values. You declare indexes on the model. Beanie creates them when you call `init_beanie()`.

## Index on one field

Put `Indexed(...)` in `Annotated[type, Indexed(...)]` on the field. Extra arguments go to MongoDB.

```python
from datetime import datetime
from typing import Annotated

import pymongo

from beanie import Document
from beanie.fields import Indexed


class Article(Document):
    slug: Annotated[str, Indexed(unique=True)]
    title: Annotated[str, Indexed()]
    body: Annotated[str, Indexed(index_type=pymongo.TEXT)]
    created: Annotated[datetime, Indexed(expireAfterSeconds=3600)]
```

- `unique=True` makes MongoDB refuse a second document with the same value. The write raises `DuplicateKeyError`.
- `index_type` sets the kind of index. The default is ascending. Other values are `pymongo.DESCENDING`, `pymongo.TEXT`, `pymongo.GEOSPHERE` and so on.
- `expireAfterSeconds` makes a TTL index. MongoDB deletes the document that long after the time in the field.

`Annotated[str, Indexed()]` is the form to use, with any type. The call `Indexed(str)` of Beanie 2 still works in 3.x and returns the same `Annotated` form, with a `DeprecationWarning`; it will be removed in a future release.

A field takes one `Indexed(...)` mark. A second one on the same field (`Annotated[str, Indexed(unique=True), Indexed(name="other")]`) is refused by `init_beanie()` with a `ModelError` whose hint says to put further indexes in `Settings.indexes`.

`Indexed(...)` works on the fields of a `Document`. Inside an embedded `BaseModel`, a dataclass (pydantic's or the standard one) or a `TypedDict` (`address: Address` where `Address` has a field marked with `Indexed()`; the same for `stamp: Stamp` where `class Stamp(TypedDict)` has `code: Annotated[str, Indexed()]`) it has no effect, so `init_beanie()` refuses it with a `ModelError`. Declare an index on the embedded field in `Settings.indexes` with its dotted name instead, for example `IndexModel([("address.city", 1)])`. For a `dict[str, Address]` the stored name has the key in it (`"places.<key>.city"`: replace `<key>` with the key you index). The check looks through lists, dicts, optional fields and nested structures of the three kinds; a document inside a field (a `Link`) is another collection and is not looked into. A type that cannot be read (a name that exists only for the type checker, or only inside a function) is not looked into and is not refused.

To search a text index, use the `Text` operator, see [Finding](find.md).

## Optional fields

`Annotated[str, Indexed(...)]` can be used inside `| None` (or `Optional[...]`). The field still gets its index:

```python
class Invoice(Document):
    number: Annotated[str, Indexed(unique=True)]
    external_ref: Annotated[str, Indexed(unique=True)] | None = None
```

Both fields get a unique index at `init_beanie()`. Inside a `list[...]`, `set[...]`, `frozenset[...]` or `tuple[X, ...]` the written form `list[Annotated[str, Indexed()]]` makes a multikey index; the old call `list[Indexed(str)]` still gives no index, as in Beanie 2. Inside a `dict[...]` or another wrapper there is no index.

A unique index counts a missing field and a `null` as the same value. Two invoices without an `external_ref` collide on the second insert. If many documents leave the field empty, leave `null` out of the index with a partial filter:

```python
external_ref: (
    Annotated[
        str,
        Indexed(
            unique=True,
            partialFilterExpression={"external_ref": {"$type": "string"}},
        ),
    ]
    | None
) = None
```

A project that upgrades from an earlier version can get new indexes from this rule. See [Indexes on optional fields: upgrading](indexed-optional-upgrade.md).

## Compare with the indexes in the database

`IndexModelField` describes one index. Two descriptions are equal when their keys (names, directions, order) and options are equal. The `name` of the index is one of the options, so the same keys under another name are not equal. Two methods help when you check the database by hand:

```python
from pymongo import IndexModel

from beanie.fields import IndexModelField

declared = IndexModelField(
    IndexModel(
        [("room", 1), ("starts_at", -1)],
        name="room_starts_at",
        unique=True,
    )
)
other = IndexModelField(IndexModel([("starts_at", 1), ("room", 1)]))

declared.same_fields(other)  # True: the same field names
declared == other  # False: the keys differ
```

`same_fields()` compares the sorted field names only. Use it to find an index that covers the same fields but was made another way.

`IndexModelField.from_pymongo_index_information()` turns what pymongo reports into descriptions. It makes no database call of its own, and it leaves out the default index on `_id`:

```python
info = await Booking.get_pymongo_collection().index_information()
stored = IndexModelField.from_pymongo_index_information(info)

declared_is_there = declared in stored
```

Two static methods of `IndexModelField` work on lists of descriptions, as in Beanie 2:

- `IndexModelField.list_to_index_model(items)` gives the pymongo `IndexModel` of each description, in the same order.
- `IndexModelField.merge_indexes(left, right)` joins two lists. An index of `right` replaces the one of `left` with the same keys or the same name, and keeps the place of the first one; the rest of `right` is added at the end. If the two differ in more than the name, a warning is logged (`Index on ('room',) is declared twice with different options ...; the later one is used`).

```python
first = IndexModelField(IndexModel([("room", 1)], name="room_1"))
second = IndexModelField(
    IndexModel([("starts_at", -1)], name="starts_at_-1")
)
unique = IndexModelField(
    IndexModel([("room", 1)], name="room_1", unique=True)
)

[i.name for i in IndexModelField.merge_indexes([first, second], [unique])]
# ["room_1", "starts_at_-1"]: the unique one took the place of the first
IndexModelField.list_to_index_model(
    [first, second]
)  # [IndexModel(...), IndexModel(...)]
```

## Index on several fields

Declare it in `beanie_config = DocumentConfig(indexes=[...])` with a pymongo `IndexModel`:

```python
import pymongo
from pymongo import IndexModel

from beanie import Document, DocumentConfig


class Booking(Document):
    room: str
    starts_at: datetime

    beanie_config = DocumentConfig(
        indexes=[
            IndexModel(
                [
                    ("room", pymongo.ASCENDING),
                    ("starts_at", pymongo.DESCENDING),
                ],
                name="room_starts_at",
                unique=True,
            ),
        ]
    )
```

Use `beanie_config = DocumentConfig(indexes=[...])` for any option that `Indexed()` cannot express. Give the index a `name`, so you can find it later. Two entries of one list with the same name are refused by `init_beanie()` with a `ModelError` (`two indexes of Booking are named 'room_starts_at'`, hint `Give each index its own name.`); an index is never dropped silently.

For indexes that need no extra options, `DocumentConfig.indexes` also accepts the 2.x shorthand forms (a bare field name for an ascending index, a list of `(field, direction)` pairs, or a `{field: direction}` dict) alongside `IndexModel`. Options such as `name` or `unique=True` need `IndexModel`:

```python
class Reservation(Document):
    code: str = ""
    room: str = ""
    starts_at: str = ""
    created: str = ""
    slug: str = ""

    beanie_config = DocumentConfig(
        indexes=[
            "code",
            [("room", 1), ("starts_at", -1)],
            {"created": -1},
            IndexModel([("slug", 1)], name="by_slug", unique=True),
        ]
    )
```

An entry of `DocumentConfig.indexes` and an `Indexed(...)` mark on the same field with the same keys are one index: the entry of `DocumentConfig.indexes` wins, and a warning is logged when the options differ. The same field in another direction (`("room", 1)` and `("room", -1)`) is a second index.

## Indexes in child classes

A child class that has no `beanie_config` uses the one of its parent, with its indexes. A child that defines its own `beanie_config` does not get the `indexes` list of the parent. Set `merge_indexes=True` in `DocumentConfig(...)` to add the indexes of all parent classes to its own (the `class_key` of a class family is the one setting a child keeps without asking, see [Inheritance](inheritance.md#your-own-class-id)):

```python
class Base(Document):
    kind: Annotated[str, Indexed()]

    beanie_config = DocumentConfig(
        indexes=[IndexModel([("kind", 1), ("name", 1)], name="kind_name")]
    )


class Child(Base):
    name: str

    beanie_config = DocumentConfig(merge_indexes=True)
```

`Child` then has the indexes from `Base`, including `kind_name`, and any you list in its own `beanie_config`. When both declare an index with the same keys or the same name, the nearer class wins and a warning is logged when the options differ; an index on the same field in another direction is a second index. See [Inheritance](inheritance.md).

## Indexes of a class family

Classes of one family share one collection (`is_root = True`, see [Inheritance](inheritance.md)). The indexes of all members belong to that collection: `init_beanie()` creates the indexes of every member that is in `document_models`, and one index that a child inherits from its parent is made once.

```python
class Vehicle(Document):
    color: Annotated[str, Indexed()] = ""

    beanie_config = DocumentConfig(is_root=True)


class Car(Vehicle):
    plate: Annotated[str, Indexed()] = ""


class Bicycle(Vehicle):
    frame: Annotated[str, Indexed()] = ""


await init_beanie(database=db, document_models=[Vehicle, Car])
# indexes of the collection Vehicle: color_1, plate_1

await init_beanie(
    database=db, document_models=[Bicycle], allow_index_dropping=True
)
# color_1, frame_1, plate_1: dropping keeps the indexes that any member declares,
# also those of a member that is not in this call
```

The order of the list does not change the result. If two members declare an index on the same key with other options (`Indexed()` in the parent, `Indexed(unique=True)` in a child), `init_beanie()` raises `InitError` that names every class and the field, before it makes the collection.

## Inspect index names and usage

Read the index names and server `$indexStats` entries for a model's collection directly through the ODM without injecting a scope `$match` stage. Both methods follow an active `with db:` context block and forward extra PyMongo keyword options:

```python
names = await Article.index_names()
stats = await Article.index_usage(max_time_ms=5000)
```

## What happens at start

`init_beanie()` creates the indexes that are missing. It does not touch indexes that are in the database but not in the model.

If you change the options of an index that already exists, MongoDB refuses to create the new version: you get pymongo's `OperationFailure` with code 86 (the database holds an index with the same name and other options). An index you made by hand on the same keys under another name gives the same error with code 85. A unique index that the data breaks gives a `DuplicateKeyError` with code 11000. An invalid index specification or incompatible options (such as mixing `partialFilterExpression` and `sparse=True`) gives an `OperationFailure` with code 67. All four are also errors of Beanie (`ExternalError`) with `database` and `collection` set, a text that names the indexes and the collection, and no value of your data. For code 85 and 86 the hint tells you to start once with `allow_index_dropping=True`; for code 11000 it tells you to change or remove the documents that repeat the value, or to make the index not unique; for code 67 it tells you to check the index keys and options in the model declaration (`__cause__` holds the server reason).

With `allow_index_dropping=True` Beanie builds non-colliding new indexes first, replaces colliding indexes one by one (dropping only the blocking index before rebuilding it), and drops remaining undeclared indexes only after all new indexes succeed. If building a replacement for a colliding index fails after its previous version was dropped, non-colliding and other obsolete indexes stay intact, and the raised error and its hint name the colliding index(es) that were already dropped.

```python
await init_beanie(
    database=client.shop,
    document_models=[Article],
    allow_index_dropping=True,
)
```

Dropping an index also removes any other index you created by hand on that collection. This includes a compound index that holds `_id`, for example on `a` and `_id`, if no model declares it. The default index on `_id` alone and MongoDB's server-made time-series index (`<meta_field>_1_<time_field>_1`) are never dropped. A compound index that holds `_id` and that the model declares is matched with the declaration and is not created again at every start. Use the option for a single start, then remove it. To manage indexes yourself, pass `skip_indexes=True`. See [Initialization](init.md).
