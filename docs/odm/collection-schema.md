# Collection schema

MongoDB can check every document that is written to a collection against a `$jsonSchema` validator. With `manage_schema=True`, `init_beanie` writes that validator from your models, so a write that does not fit the model is refused by the database itself, also when it does not come from Beanie.

It is off by default. A call without the argument changes nothing in the database, as in Beanie 2.

```python
await init_beanie(db, document_models=[User], manage_schema=True)
```

To decide per class, set it in the `Settings` of the model. The setting of the class beats the argument of `init_beanie`:

```python
from beanie import Document, DocumentConfig


class User(Document):
    name: str

    beanie_config = DocumentConfig(
        manage_schema=False  # this collection never gets a validator
    )
```

## What init does

- A collection that does not exist is created with the validator.
- A collection that exists gets the validator with `collMod`. A changed model changes the validator at the next `init_beanie`.
- The level is `moderate` and the action is `error`. Moderate means that documents that are already stored and do not fit are left alone until they are changed; a write of a document that does not fit is refused.
- The user of the database needs the `collMod` right. Without it `init_beanie` raises `InitError` that says so; set `manage_schema=False` to start without the schema.
- The classes of one collection (a root class and its children) share one validator: a document passes when it fits any of the classes. The root class decides whether the collection is managed.
- `manage_schema=True` cannot be combined with `fast_start=True`: passing both raises `NotSupportedError` because `fast_start=True` makes no calls to the server.

## What gets no validator

`init_beanie` builds the schema only where it can, and does not log a warning for the rest:

- views;
- time series collections;
- a class that has a field with a type that does not translate to a schema (a tuple, or a model that contains itself). The whole collection stays without a validator.

The types that do not translate, run on MongoDB 8.0: `tuple` and `NamedTuple`, a model that contains itself and `SecretStr`. A class with one such field gets no validator for the whole collection; the model still checks every write that goes through Beanie. Everything else of the matrix below translates, also a flag enum (`IntFlag`): its field takes any whole number, because `READ | WRITE` is a value of the field that is not a member. A type that is stored as a plain value translates to the form it is stored in: `Sensitive[T]` and a `NewType` as the type inside, `pathlib.Path`, the URL types of pydantic (`HttpUrl`, `AnyUrl`) and `IPv4Address` as a string, `Mapping[K, V]` as an object, `Sequence[T]` and `deque[T]` as an array. So another client that writes a number into a field of `Sensitive[str]` gets the error 121 from the database.

`init_beanie(..., databases=[...], manage_schema=True)` gives the schema to the main database and to every database of the list, with no flag of its own. `add_database(db, document_models=[...], manage_schema=True)` has its own flag, off by default.

## What the schema says

The schema describes the stored form of the document, not the Python form: the alias is the stored name, a `Decimal` is a `Decimal128`, a `date` is a datetime, a `UUID` and `bytes` are binary data, a `Link` is a reference object. The keys Beanie stores next to the fields (revision, soft delete) have the names the class stores them under. A field without a default is required; the `_id` is never required. Extra fields that are not in the model are allowed.

## Check what is on a collection

```python
options = (await db.list_collections(filter={"name": "user"}).to_list())[0][
    "options"
]
print(options["validator"], options["validationLevel"])
```

`beanie inspect` shows the validators of a live database too.

## Corner cases

A model can accept a value that the schema refuses and the other way round. The cases below were run on a real MongoDB, each in both directions: a value that the model saves must pass the schema, and a value of the wrong type written by another client should be refused.

What was checked and agrees: `int`, `float`, `str`, `bool`, `datetime`, `date`, `timedelta`, `Decimal`, `UUID`, `bytes`, `PydanticObjectId`, `Optional`, unions, discriminated unions, `Literal`, `str` and `int` enums, lists, sets, frozen sets, nested models, lists of models, `dict[str, Any]`, `Annotated` fields, aliases (the stored name), links, `$inc` and upserts, and several classes in one collection (`anyOf` of their schemas). In each case the model's own save passes the schema, and a wrong BSON type is refused with code 121.

The limits, so that you know what `manage_schema=True` does not protect:

| Case | What happens | Why |
|---|---|---|
| `Any`, and any field typed `Any` | the schema takes every value | the type says so |
| `time` | the schema takes any text | a time is stored as the text of the time; the schema does not check the format |
| a tuple field | the whole collection has no validator | the translator has no schema for a tuple (see "What gets no validator") |
| `extra="forbid"` | a row with an extra key is taken by the schema | the schema does not forbid extra keys; the model reads such a row and drops the key |
| format rules of the model (`gt`, `min_length`, validators that change a value) | not in the schema | the schema checks the type, the model checks the rule on every save through Beanie |
| a write that does not go through Beanie (a driver, `mongosh`, another service) | checked by the schema only, never by the model | the schema is the only guard there |

A `dict` is checked by the type of its values: `dict[str, int]` refuses `{"k": "v"}` (it used to take it, and the model could not read the row back).

### Rows stored before the schema

The level is `moderate`, so a row that is already in the collection and does not fit (for example a row without a field that you made required later) is left alone: an update of such a row is taken whatever it sets. The model cannot read that row (`StoredDataError`), so the schema does not help you find it; add the field to the old rows with an update before you make it required. A new row of the same shape is refused. A rolling deploy (the old and the new version of the application at the same time) writes with both models: the old version is refused when it writes without a field that the new schema requires.

### Which writes the schema stops

Checked on a real server, each refused with code 121 and nothing changed: an `$set`, an `$inc` or a pipeline update with a wrong type, an upsert with `$setOnInsert` of a wrong type, `$set` to `null` of a field that is not nullable, `$unset` or `$rename` of a required field, a `replace_one` whose new document lacks a required field. A bulk insert with one bad row stops at it (ordered) or writes the other rows (unordered). A whole number written as a double (`5.0`) for an `int` field is refused; an integer for a `float` field is taken. A computed field is not stored, so the schema does not see it; a validator of the model that converts a value runs only in the model (the text `"5"` for an `int` field is refused by the schema when another client writes it).

An update operator with a wrong type (`{"$set": {"n": "x"}}`) is refused by the schema with code 121, and nothing is changed. Until you are sure of your write paths, try them against a copy of the database before you turn `manage_schema` on in production.
