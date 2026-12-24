# Defining documents

A document class describes one MongoDB collection. You write it like a Pydantic model and inherit from `Document`.

```python
from typing import Annotated
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Indexed


class Address(BaseModel):
    city: str


class User(Document):
    email: Annotated[str, Indexed(unique=True)]
    name: str
    age: int | None = None
    address: Address | None = None
```

Give every document class to `init_beanie()` before you use it, see [Initialization](init.md).

## Fields

Fields are Pydantic fields. Types, defaults, `Field()` options and validators work as in Pydantic, and Beanie validates a document every time you create it.

```python
from pydantic import field_validator


class User(Document):
    name: str

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        return value.strip()
```

A nested Pydantic model, like `Address` above, is stored inside the document. A reference to a separate document is a link, see [Relations](relations.md).

Beanie adds a few types for values MongoDB stores in its own way:

| Type | Use |
|---|---|
| `PydanticObjectId` (also `BeanieObjectId`) | A MongoDB ObjectId that Pydantic can validate and serialize to JSON. It accepts an ObjectId or 24 hex digits as text, in lower or upper case (the case does not matter). `None` is an error for a required field. |
| `DecimalAnnotation` from `beanie.fields` | A `Decimal` stored as MongoDB `Decimal128`. A plain `Decimal` field is stored and read the same way, so the annotation is optional, also inside lists, unions, tuples and nested models. Two cases read the stored `Decimal128` as it is: a field with a validator of yours that runs first (it sees the stored value), and a union that has a member taking any value (`Any`, `object` or `Decimal128`). |
| `BsonBinary` | MongoDB binary data (`bson.Binary`). It accepts `bytes` and converts them. In JSON it is base64 text, in and out: `model_dump_json()` writes `{"b": "//4="}`, `model_validate_json()` and `model_validate({"b": "//4="})` (the way FastAPI checks a request body) read it back, and the JSON schema is a string with the format `base64`. A dump in Python mode keeps the `bson.Binary`; JSON does not carry the subtype of the binary. Text that is valid base64 (for example `"abcd"`) is decoded as base64 when it is given as a `str`; text that is not base64 is refused with the error type `binary_needs_base64` and an example: a character outside the alphabet (`"!!"`, a space, a line break, the URL-safe `-` and `_`), a wrong padding (`"===="`, `"abc"`) or a non-ASCII letter. The empty text is the empty binary. |
| `Sensitive[T]` from `beanie.fields` | Wraps a secret or PII value so it is redacted in `repr()`, logs, and Pydantic error messages, and tracked by `beanie sensitive` and admin/MCP access rules. See [Sensitive fields](sensitive.md). |

MongoDB `Decimal128` can hold `NaN` and `Infinity`. Pydantic refuses them for a `Decimal` field by default, so a stored row with one of them is answered with `StoredDataError` that names the collection, the `_id` and the field (`p (finite_number)`). Beanie leaves this to Pydantic: to read them, say so on the field. Writing a `Decimal` that `Decimal128` cannot hold raises `ModelError`: more than 34 digits, an exponent out of range, a `NaN` with a payload, and a signaling `Decimal("sNaN")` (it was written as a quiet `NaN` without a word before). The text names the model and the field (`Prices.price: Cannot encode a Decimal as Decimal128: ...`) and the hint says what to do.

```python
from decimal import Decimal

from pydantic import Field

from beanie import Document


class Price(Document):
    p: Decimal = Field(allow_inf_nan=True)
```

With this field `Decimal("NaN")`, `Decimal("Infinity")` and `Decimal("-Infinity")` are read as they are stored.

Some Python types have no MongoDB type of their own. Beanie stores them like this:

| Python type | Stored as |
|---|---|
| `bytes`, `bytearray`, `memoryview` | Binary (subtype 0). |
| `datetime.date` | A datetime at midnight. |
| `datetime.time` | Text, `"09:30:00"`, `"09:30:00.250000"` or `"09:30:00+02:00"`, the form Pydantic reads and writes. A queried value is sent in the same form. The text sorts like the time of day for times without a time zone. The form is part of your data: it cannot change later without a migration. |
| `datetime.timedelta` | A number of seconds. |
| `re.Pattern` | A MongoDB regular expression (`bson.Regex`) with the flags of the pattern. A `re.Pattern`, `re.Pattern[str]` or `re.Pattern[bytes]` field, also inside `Optional`, a list, a dict or a nested model, reads it back as an equal pattern (same pattern and flags; a bytes pattern has no `UNICODE` flag), and two writes are refused with a `ModelError` and a hint, because the stored regex is text with the flags `i l m s u x` only and the pattern would change without a sign: a pattern with `re.ASCII`, text or bytes (MongoDB has no flag for it, so write the class `[a-zA-Z0-9_]` instead of `\w`; refused everywhere a pattern is written: in a document, also in an `Any` field, in an update value, in a pipeline update and in a query value), and a bytes pattern in a field typed plain `re.Pattern` or `re.Pattern[str]` (it would read back as text: type the field `re.Pattern[bytes]`; refused in a document, in a child class of the family that the update names, in the values of `$set`, `$setOnInsert`, `$min`, `$max`, `$push` and `$addToSet`, and in the pipeline stages `$set`, `$addFields`, `$project`, `$replaceWith` and `$replaceRoot`; a query value is not read back, so it is not checked). A field with a validator of your own that runs first (`BeforeValidator`) gets the stored `bson.Regex` as it is, like a `Decimal`. A stored regex that Python cannot compile (MongoDB's engine is PCRE) is a `StoredDataError` that names the field with the code of Pydantic, `regex (pattern_type)`, and the hint of every stored row that does not fit; to read such a row, type the field `bson.Regex`. |

### A binary field in a FastAPI route

A `BsonBinary` field is base64 text in JSON, in a response and in a request body, so one model serves both and the same value goes out and comes back:

```python title="routes.py" hl_lines="10 15 19"
from fastapi import FastAPI
from pydantic import BaseModel

from beanie.fields import BsonBinary

app = FastAPI()


class Blob(BaseModel):
    data: BsonBinary  # (1)!


@app.get("/blob", response_model=Blob)
def read_blob():
    return Blob(data=b"\xff\xfe")  # (2)!


@app.post("/blob")
def write_blob(blob: Blob):  # (3)!
    return {"size": len(blob.data)}  # 2
```

1. `BsonBinary` accepts `bytes` or `bson.Binary` in Python and standard base64 strings in JSON.
2. Serializes to `{"data": "//4="}` in JSON responses.
3. Decodes `{"data": "//4="}` from the request body back to binary data (`len == 2`), or returns HTTP 422 with `binary_needs_base64` on invalid base64.

The OpenAPI schema of the field is a string with the format `base64`. A body whose text is not base64 gets the 422 answer of FastAPI with the error of Pydantic.

## The id field

Every document has an `id` field. It is `None` until the document is saved, then it holds the `_id` that MongoDB created, an ObjectId by default.

The key `_id` belongs to this field. Another field that is stored under `_id` or read from it (`Field(alias="_id")`, `validation_alias="_id"`, also in an `AliasChoices`) raises `ModelError` when the class is made; to choose the type of the id, declare it as `id: int = Field(alias="_id")`. A field of the model may be stored under the name `id` (`code: int = Field(alias="id")`): the row then holds the `_id` of the document and the field `id` side by side, and each is read back into its own field. The key `id` builds the field that is stored under it (`Coded(id=3)`, a body `{"id": 3}`), and the id of the document is then built from `_id` only: pass it as the key `_id` (`Coded(**{"_id": ObjectId(), "id": 3})`), never as the attribute `id`, which is the field. Such a class reads no field by its name alone (`validate_by_name` and `populate_by_name` are off for it), so each field with an alias keeps its name as the last choice and `Coded(code=3)` works; a class with `validate_by_alias=False` and a field read from `id` raises `ModelError` when it is made.

```python
user = User(email="ann@example.com", name="Ann")
user.id  # None
await user.insert()
user.id  # ObjectId(...)
```

You can use another type. Declare `id` yourself, with a default, so that new documents get a value:

```python
import uuid

from pydantic import Field


class Event(Document):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)  # type: ignore[assignment]
    title: str
```

`Document` declares `id` as `BeanieObjectId | None`, so a type checker (mypy, pyright) reports your own type as an incompatible override. The comment `# type: ignore[assignment]` silences that one line; Beanie itself uses your type at run time. The same note is needed for any other id type (`str`, `int`).

UUIDs need one more setting on the pymongo client, because pymongo cannot encode them otherwise:

```python
client = AsyncMongoClient(uri, uuidRepresentation="standard")
```

!!! warning "`id` must have one concrete type"
    `id` must be annotated with a single concrete type (optionally `| None`), such as `PydanticObjectId`, `UUID`, `str`, `int`, or `dict[str, Any]`. Declaring `id: Any` (including `id: Any | None` or `Annotated[Any, ...]`) or a multi-type union such as `id: int | str` raises `ModelError` at `init_beanie()`.

## Indexes

Mark a field with `Indexed()` to create an index on it when you call `init_beanie()`. Extra arguments go to MongoDB, for example `unique=True`. Writing a second document with the same value then raises pymongo's `DuplicateKeyError`.

```python
from typing import Annotated


class User(Document):
    email: Annotated[str, Indexed(unique=True)]
    nick: Annotated[str, Indexed()]
```

The `Annotated` form keeps the real type in the annotation, which helps with unions and generic types. Indexes over several fields, text indexes and other options are in [Indexes](indexes.md).

## Settings

Options for the whole class go into `beanie_config = DocumentConfig(...)` (the legacy inner `class Settings:` still works in 3.0 with a `DeprecationWarning`).

```python title="models.py" hl_lines="12-22"
import pymongo
from pymongo import IndexModel

from beanie import Document, DocumentConfig


class User(Document):
    name: str
    age: int | None = None

    beanie_config = DocumentConfig(
        name="people",  # (1)!
        keep_nulls=False,  # (2)!
        indexes=[  # (3)!
            IndexModel(
                [("name", pymongo.ASCENDING), ("age", pymongo.DESCENDING)],
                name="name_age",
            ),
        ],
    )
```

1. Overrides the default MongoDB collection name (`User` -> `"people"`).
2. Omits fields whose value is `None` when writing documents to MongoDB.
3. Declares compound indexes created during `init_beanie()`.

The collection name is the class name unless you set `name`. The 2.x inner class `Collection` was removed: a document class that has it (also in a base class) raises `ModelError` at `init_beanie`, with the class named and a hint to write `class Settings` instead.

| Setting | Meaning |
|---|---|
| `name` | The collection name. |
| `indexes` | A list of pymongo `IndexModel` or shorthand key forms (a field name, a list of `(field, direction)` pairs, or a `{field: direction}` dict), see [Indexes](indexes.md). |
| `merge_indexes` | Whether a subclass merges its `indexes` with its parent's indexes, see [Indexes](indexes.md) and [Inheritance](inheritance.md). |
| `search_indexes` | Atlas Search, Vector Search, and `AutoEmbedIndex` declarations, see [Search](atlas-search.md) and [Vector search](vector-search.md). |
| `auto_embed` | Automatically compute embeddings on write for `Embedded` fields, see [Vector search](vector-search.md). |
| `keep_nulls` | `True` by default. With `False`, fields that are `None` are not written to the database. |
| `bson_encoders` | Custom encoders, `{type: function}`. An encoder is used for a value of its type or of a subclass (the exact type first, then the order of the dict), it replaces the built-in rule for that type, it is applied to values and not to dict keys, and what it returns is stored as it is and not encoded again. It applies to the stored document and to the values of queries and updates of the class. A key that is not a class or a value that is not callable is refused by `init_beanie` with a `ModelError` and a hint. |
| `projection` | The projection used when a query gives none. Without it, queries ask for the declared fields only. |
| `manage_schema` | Manage a MongoDB JSON Schema collection validator from the model at `init_beanie()`, see [Collection schema](collection-schema.md). |
| `use_cache`, `cache_capacity`, `cache_expiration_time`, `cache_backend` | The query cache, see [Query cache](cache.md) and [Distributed cache](../batteries/cache.md). |
| `use_state_management` and related | Track changes in memory, see [State management](state-management.md). |
| `validate_on_save` | Validate again before every save, see [On save validation](on-save-validation.md). |
| `use_revision`, `revision_key` | Protect against lost updates and customize the stored revision field name (default `_revision_id`), see [Revision](revision.md). |
| `use_soft_delete`, `deleted_key` | Enable soft delete and customize the stored deletion timestamp field name (default `_deleted_at`), see [Soft delete](soft-delete.md). |
| `is_root`, `class_key`, `class_value` | Class-family inheritance root marker and discriminator key/value, see [Inheritance](inheritance.md) and [Multi-model pattern](multi-model.md). |
| `timeseries` | A time series collection, see [Time series](time-series.md). |
| `max_nesting_depth`, `max_nesting_depths_per_field` | How deep links are followed, see below. |
| `max_linked_ids` | How many documents a write through a link criterion may select (default 500 000), see [the limit of ids](multi-doc-atomicity.md#the-limit-of-500-000-ids). |

## Nested document depth

Linked documents can have links of their own, and the chain can loop. `max_nesting_depth` limits how many levels a query follows when it loads links. The default is 3.

```python
class House(Document):
    door: Link[Door]

    beanie_config = DocumentConfig(max_nesting_depth=2)
```

To set a depth for single fields, use `max_nesting_depths_per_field`, a dictionary from field name to depth:

```python
    beanie_config = DocumentConfig(max_nesting_depths_per_field={"door": 1})
```

The values of the model are a ceiling: a query can only lower them with its `nesting_depth` and `nesting_depths_per_field` arguments, never raise them, see [Relations](relations.md#how-deep-to-load).

## What is written to the database

Beanie writes the field values of the document as they are. It does not call Pydantic serializers when saving, so `field_serializer` and similar functions do not change what is stored. Computed fields (`computed_field`) are not stored at all. They are calculated again when the document is read.

A dataclass, the standard one or Pydantic's, is stored as a document of its fields, like an embedded model: by the alias of a field when it has one, with the values written as for any other field, also inside a list, a dict, a set or another dataclass. It reads back as the dataclass of the field. An instance of a subclass in a field typed with its base class is written with its own fields and reads back as the base class. A query path follows the fields of a dataclass like those of an embedded model (`Landmark.point.x == 3`).

If you need to change a value before it is saved, do it in a validator, or in an [action](actions.md) that runs before the save.

### In-memory values after a write

Beanie follows one rule for the object in memory after a write:

- A write that reloads the document from MongoDB (`save_changes()`, `update()`, `set()`, `inc()`, `current_date()`, without a `BulkWriter`) updates the object so it reflects what MongoDB returned.
- A write that does not reload (`insert()`, `save()`, `replace()`, or any write queued on a `BulkWriter`) leaves the object in memory unchanged.

For example, MongoDB stores every `datetime` in UTC without a time zone:

```python
plus_two = timezone(timedelta(hours=2))
moment = await Moment(
    when=datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)
).insert()
moment.when  # datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)

await moment.save()
moment.when  # datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)

await moment.replace()
moment.when  # datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)

moment.when = datetime(2026, 1, 3, 12, 0, tzinfo=plus_two)
await moment.save_changes()
moment.when  # datetime(2026, 1, 3, 10, 0) (naive UTC)
```

On a client made with `tz_aware=True`, the reloaded value after `save_changes()` or `update()` is in UTC (`tzinfo=timezone.utc`).

## How values are stored

Some Python values have more than one way to be written. This is what Beanie does with them.

### Sets

A `set` or `frozenset` is stored as a sorted list. A set of items that can be compared gives the same list every time, in every process. It reads back as a set.

```python
class Basket(Document):
    tags: set[str] = set()


await Basket(tags={"b", "a", "c"}).insert()
# stored: {"tags": ["a", "b", "c"]}
```

Items of different types come in a fixed order of their types (`None`, numbers, text, and so on), then by value inside a type. Objects that cannot be compared with `<` do not make the sorting raise, but their order is not fixed: it can change from one process to the next.

### Keys of a dict

A key of a dict is stored as text, because a MongoDB document has text keys only. An enum member is stored as its value, and a number as its digits. A key reads back as the type of the field, so `dict[int, str]` gives you `int` keys again.

```python
class Palette(Document):
    colors: dict[Color, int] = {}
    counts: dict[int, str] = {}


await Palette(colors={Color.RED: 1}, counts={20: "b"}).insert()
# stored: {"colors": {"r": 1}, "counts": {"20": "b"}}
```

Two keys that give the same text cannot both be stored. `{1: "a", "1": "b"}` in a field of type `dict[Any, Any]` raises `ModelError`. The text names neither the keys nor the values, so a secret in them does not reach a log.

```python
class Loose(Document):
    data: dict[Any, Any] = {}


await Loose(data={1: "a", "1": "b"}).insert()  # ModelError
```

### Dates and times with a time zone

A `datetime` with a time zone is converted to UTC when it is stored. A `datetime` without a time zone is stored as it is and counts as UTC. MongoDB keeps no zone, so a document you read back has none unless your client is made with `tz_aware=True`. Then every `datetime` comes back in UTC.

```python
plus_two = timezone(timedelta(hours=2))
await Moment(when=datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)).insert()
# stored: datetime(2026, 1, 2, 10, 0), that is 10:00 UTC
```

In memory, `insert()`, `save()` and `replace()` do not reload, so the object keeps the time zone you gave; `save_changes()` and `update()` reload, so the object reflects what MongoDB returned (naive UTC on a default client, or UTC with `tz_aware=True`). See [In-memory values after a write](#in-memory-values-after-a-write).

`date`, `time` and `timedelta` are in the table above.

### A field that is left out when it has a value

`Field(exclude_if=...)` leaves a field out of a dump, but Beanie does not run that rule when it stores a document. A field that you wanted to leave out would be written without a word. So `init_beanie` raises `ModelError` for a class that has such a field, also inside a nested model, a list or a dict. Write `exclude=True` to keep a field out of the stored document, or take the field out of the model.

```python
class Secret(Document):
    token: str = Field("t", exclude_if=lambda value: True)


await init_beanie(database=db, document_models=[Secret])  # ModelError
```

## Pydantic features not supported

Beanie's native encoder reads field values directly instead of running Pydantic's dump pipeline. The table below lists Pydantic serialization options that Beanie does not honor when storing documents:

| Pydantic feature | What happens in Beanie | What to use instead |
|---|---|---|
| `@field_serializer` | Ignored when writing to MongoDB (raw field value is stored; still runs on `model_dump()` and `model_dump_json()`). | Change the value in a Pydantic validator or a before-save [action](actions.md), or use `Settings.bson_encoders` for a type. |
| `@model_serializer` | Ignored when writing to MongoDB (raw field values are stored; still runs on `model_dump()` and `model_dump_json()`). | Change field values in a Pydantic validator or a before-save [action](actions.md). |
| `@computed_field` | Not stored in MongoDB; calculated again when accessed on the loaded document. | Store a regular field populated by a validator or before-save [action](actions.md) if you need to query or index it. |
| `Field(serialization_alias=...)` | Ignored when writing to MongoDB (the field name is stored; still used by `model_dump(by_alias=True)`). | Use `Field(alias=...)` to set the stored MongoDB key name. |
| `Field(exclude_if=...)` | Refused at `init_beanie` with `ModelError` (also inside nested models, lists, and dicts). | Use `Field(exclude=True)` to always omit a field from storage, or remove the field from the document model. |
