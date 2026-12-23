# Sensitive fields

`Sensitive[T]` is a type for a value that must not show up by accident: in a `print`, a log line, a `repr` or a JSON dump of an object. It works like pydantic `SecretStr`, for any type `T`.

```python
from beanie import Document
from beanie.fields import Sensitive


class Customer(Document):
    name: str
    email: Sensitive[str]
```

```python
customer = Customer(
    name="Ann", email="ann@example.com"
)  # a plain value is accepted and wrapped
print(customer.email)  # [redacted]
print(repr(customer.email))  # Sensitive('[redacted]')
customer.model_dump_json()  # {"name": "Ann", "email": "[redacted]", ...}
customer.email.reveal()  # 'ann@example.com'  (the only way to the real value)
```

Your type checker reads `Customer(email="ann@example.com")` as a wrong argument, as it does for `SecretStr`: pass `Sensitive[str]("ann@example.com")` or let pydantic validate a dict.

## Only `Sensitive[T]` marks a field

The admin panel, the MCP server, the introspection and the exports mark a field as sensitive only when its type is `Sensitive[T]`. A `SecretStr` or `SecretBytes` field is a plain type of pydantic: pydantic masks it in `repr` and in a JSON dump of the object, and Beanie does nothing more with it. To protect a value inside the object, use `Sensitive[T]`:

```python
from pydantic import SecretStr

from beanie import Document
from beanie.fields import Sensitive


class Service(Document):
    name: str
    api_key: Sensitive[
        str
    ]  # protected in repr, logs and dumps; marked in describe
    old_key: SecretStr  # pydantic masks it in repr and in a JSON dump
```

## What the type does

- `repr`, `str`, `format` and an f-string show `[redacted]`. Nothing else.
- `model_dump_json()` and `model_dump(mode="json")` write `[redacted]`. Plain pydantic, with the schema of the type: no serializer is put on the model, no setting is changed.
- The JSON schema (`model_json_schema()`, OpenAPI of FastAPI): for a request body it is the schema of `T` with `writeOnly: true`; for a response it is a string with `format: password` and `writeOnly: true`, so a client never expects the real value back.
- `model_dump()` (python mode) gives the `Sensitive` object itself. Call `.reveal()` on it for the value.
- `.reveal()` returns the real value. That call in the code is the place where a secret is let out; a search for `.reveal(` finds all of them.
- The value is held as it is: `Sensitive[list[Card]]` holds a list of models.
- It is equal to a plain value with the same content (`customer.email == "ann@example.com"` is `True`). It is not hashable, has no length and no iteration, and cannot be changed.
- `Sensitive[T]` follows pydantic `Secret[T]`: it is one class, and `Sensitive[int]` only tells the model what a field holds. The field checks the value as `T` when the model is filled: a `Sensitive[int]` field given `"abc"` fails with a `ValidationError` that does not echo the value. The constructor checks nothing: `Sensitive[int]("abc")` holds `"abc"`.

## Assignment on nested models

Automatic wrapping on attribute assignment (`customer.email = "new@example.com"`) works only at the root of a `Document`, where `Document.__setattr__` wraps plain values into `Sensitive`. Beanie does not patch Pydantic's `BaseModel`, so assigning a plain value to a `Sensitive[T]` field on a nested `BaseModel` leaves the plain value unwrapped.

Wrap the value explicitly with `Sensitive(...)`, or enable `validate_assignment=True` on the nested `BaseModel`:

```python
from pydantic import BaseModel, ConfigDict

from beanie import Document
from beanie.fields import Sensitive


class Card(BaseModel):
    pin: Sensitive[str]


class ValidatedCard(BaseModel):
    model_config = ConfigDict(validate_assignment=True)
    pin: Sensitive[str]


class Account(Document):
    secret: Sensitive[str]
    card: Card
    validated_card: ValidatedCard


account = Account(
    secret="init",
    card=Card(pin="1111"),
    validated_card=ValidatedCard(pin="2222"),
)

account.secret = "next"  # wrapped: Sensitive('[redacted]')
account.card.pin = "9999"  # plain str, NOT wrapped
account.card.pin = Sensitive("9999")  # workaround 1: wrap explicitly
account.validated_card.pin = (
    "8888"  # workaround 2: wrapped via validate_assignment=True
)
```

## In the database and in queries

The database holds the plain value, as it does for `SecretStr`. Reading a document gives the wrapper again.

```python
await Customer.find(Customer.email == "ann@example.com").to_list()
await Customer.find(
    Customer.email == Sensitive[str]("ann@example.com")
).to_list()
await customer.set({Customer.email: "new@example.com"})
```

Both a plain value and a `Sensitive` value are accepted in a query. A path below a wrapped model (`Customer.card.number == "4111"`) works. An index on the field works as on any field. `save_changes()` and `beanie_state.changes()` see a change of the field as they see any change.

## The mask is not a value

The text `[redacted]` is refused as an input of a `Sensitive` field. If a masked dump is validated again, it fails with a clear error instead of storing the mask over the secret:

```python
Customer.model_validate_json(
    customer.model_dump_json()
)  # ValidationError: the text of the mask is not a value
```

To copy data between models, use the real values: `customer.email.reveal()`. A row that already holds the text of the mask in the database stays readable.

## Reading the marked fields of a model

Beanie reads the marked paths of a model with one function (`{"email": ...}` for `Customer`). The admin panel, the MCP server and the introspection all use it, so they mark the same fields. It reads the annotations only, so it works on a class without `init_beanie()`. A field of a nested model is found as `card.number`; when the field itself is `Sensitive[...]`, the whole field is marked.

## Error texts

pydantic shows the input of a field in the text of a validation error. The error of a `Sensitive` field does not: the type checks the value inside and the error names only the kinds of the problems (`sensitive_invalid`, then the kinds such as `int_parsing`), with the input shown as `'[redacted]'` of type `str`. It holds in the constructor, in a nested model, in a list or a dict, for JSON input, in strict mode, on assignment and for a bad row read from the database. `str(error)`, `repr(error)`, `error.json()` and `error.errors()` have no value.

```python
from pydantic import BaseModel, ValidationError

from beanie.fields import Sensitive


class PinForm(BaseModel):
    pin: Sensitive[int]


try:
    PinForm(pin="secret-xyz")
except ValidationError as error:
    print(error.errors(include_url=False)[0]["type"])  # sensitive_invalid
    print("secret-xyz" in str(error))  # False
```

A field that is not `Sensitive` still shows its input in its error: the type is the mark.

### The driver error in `__cause__`

The text of a Beanie error never has a `Sensitive` value. The error of the driver that Beanie keeps as `__cause__` can: the server decides what it writes in an error, and some errors of a query (an `OperationFailure` with codes such as 2, 14 or 16755) can name a value of the filter you sent. A filter on a `Sensitive` field holds the real value, because the database compares plain values. Beanie does not cut the cause of such errors, because the developer needs it to find the fault. The rule is: the cause is for the developer. Log the text, not the cause, and do not send the cause to a client, when your filters hold `Sensitive` values.

```python
try:
    await Note.find(Note.token == secret).to_list()
except BeanieError as error:
    log.error(str(error))             # safe: no value
    # log.error(repr(error.__cause__))  # may hold a value of the filter
```

One case is cleaned for you: a duplicate key error of a unique index on a `Sensitive` field. The driver writes the stored value in it, so Beanie takes the value out of the text and of the cause, and keeps the code, the collection and the index name. The same error on a field that is not `Sensitive` keeps the value in the cause.

## The report of the sensitive fields

`beanie sensitive --models myapp.models` lists every field marked `Sensitive[T]` or `Annotated[T, Encrypted(...)]` in your models, so you can show an auditor where the sensitive data is. It reads the models only: no database, no value.

```text
$ beanie sensitive --models shop.models --format csv
model,field,label,encrypted
Customer,pin,PIN,no
Customer,card.number,,no
Order,customer,link to a model with sensitive data,no
```

A row whose label does not end with `link to a model with sensitive data` is a marked field (a field of a nested model has its dotted path). A row that ends with `link to a model with sensitive data` is a link field (with the title of the field before it, when the field has one) whose target holds sensitive data, as deep as the links go, so `Order` is in the report although it has no marked field of its own. `label` is the `title` of the field when the model gives one. `encrypted` is `yes` for a field with an `Encrypted(...)` marker (the stored value is ciphertext, see [Encryption](encryption.md)) and `no` for a plain `Sensitive[T]` field and for a link row. The formats are `table` (the default), `json` and `csv`. In CSV a cell that starts with `=`, `+`, `-`, `@`, `\t`, or `\r` gets a leading `'`, so a spreadsheet does not read it as a formula.

The same rows are in Python: `sensitive_fields(models)` gives a list of `SensitiveField` objects with `model`, `field`, `label`, `encrypted` (plus `collection` and `kind`), and `render_report(rows, ReportFormat.CSV)` (`ReportFormat` is in `beanie.platform.introspection` too: `TABLE`, `JSON`, `CSV`) writes them, both in `beanie.platform.introspection`. The `beanie sensitive` command calls the same function. The admin panel does not use the report: it reads the marked paths of a model with the function described in "Reading the marked fields of a model".

## Where Beanie hides sensitive data and where it does not

`Sensitive[T]` hides values at the **object level** (model instances, `repr`, `str`, and JSON dumps). It does **not** rewrite native queries or aggregation pipelines, and it does **not** mask fields in analytics tools (`aggregate()`, `Frame`, or notebook cells). For analytics, the Admin panel, and MCP, protection is enforced by **collection-level rights** (`Collections.NON_SENSITIVE` / `non_sensitive`, which excludes any collection with a `Sensitive[T]` field, including collections reached through links, and any collection without a model).

| Surface | Hidden by Beanie? | What happens |
|---|---|---|
| Model instance (`repr`, `str`, `format`, f-string) | Yes | Shows `[redacted]`; only `.reveal()` returns the real value. |
| `model_dump()` (python mode) | Yes (wrapped) | Returns the `Sensitive` wrapper object, whose `repr`/`str` is `[redacted]`. |
| `model_dump_json()` and `model_dump(mode="json")` | Yes | Serializes the field as `"[redacted]"`. |
| Queries (`find()`, `filter()`) | No (plain in filter) | Filters compare against plain values stored in MongoDB; returned `Document` instances wrap the field again. |
| Aggregations (`aggregate()`, native pipelines) | No | Pipelines are not rewritten and return plain data (`dict`). |
| `Frame` | No | Returns plain data (`dict`, tables, numbers); table exports (`to_pandas()`, `to_polars()`, `to_arrow()`, etc.) unwrap `Sensitive[T]` values via `.reveal()`. See [Sensitive fields and Frame](../frame/sensitive.md). |
| Notebook | No field masking | Cells inside an allowed collection read all fields; outputs of cells that read sensitive or unknown collections are **not saved** by default (controlled by admin policy), and collection access is fenced by role / `notebook_login`. See [Notebook](../batteries/admin-notebook.md#what-is-stored-of-a-result) and [Notebook security](../batteries/admin-notebook-security.md). |
| Admin panel | No field masking | Does not mask fields or rewrite queries; restrict sensitive collections via `Collections.NON_SENSITIVE` (`non_sensitive`) or explicit `Collections.SELECTED`. See [In the admin panel and in MCP](#in-the-admin-panel-and-in-mcp) and [Roles](../batteries/roles.md). |
| MCP server | No field masking | Same collection-level rights as the Admin panel; never rewrites queries or masks individual fields. |

## What it does not protect

`Sensitive[T]` protects objects: what you print, log or dump from a model. It does not protect anything that is not an object of a model:

- A native query or an aggregation pipeline runs as you wrote it. Beanie does not read, change or refuse it, and its result is plain data.
- A `Frame` is an analysis tool and returns plain data (its table exports unwrap `Sensitive[T]` values via `.reveal()`). It does not hide `Sensitive` fields: see [Sensitive fields and Frame](../frame/sensitive.md).
- MongoDB driver error payloads (`DuplicateKeyError`, `BulkWriteError`, `OperationFailure`): Beanie strips the duplicate value from a `DuplicateKeyError` (and code `11000` items in `BulkWriteError`) when the unique index covers a declared `Sensitive[T]` field, but other driver errors — such as a `BulkWriteError` whose `details["writeErrors"]` includes the full written document in `'op'` for a non-`Sensitive` failure, a `DuplicateKeyError` on a non-`Sensitive` index, or an `OperationFailure` in `__cause__` that echoes a filter value — can still carry raw values. Log `str(error)`, not `error.__cause__` or raw `error.details`. See [The driver error in `__cause__`](#the-driver-error-in-__cause__).
- A field with no `Sensitive` in its type (`Any`, `object`, a plain `dict` or `list`) is not marked. A plain value in it is written as it is, in every dump: the type is the mark, and a value that has not been wrapped has none. See the next section.
- The error text of a field that is not `Sensitive` shows its input, as pydantic does. See [Error texts](#error-texts).
- The database user can read everything its rights allow. Use the rights of the database to limit what can be read.
- `Sensitive[T]` does not encrypt. The database holds the plain value. When the stored data itself must be protected, encrypt the field (for example with MongoDB client-side field level encryption); `Sensitive[T]` only keeps the value out of printouts, logs and dumps of an object.

## A field that the driver encrypts

`Sensitive[T]` is a mark "do not show by default" (print, log, dump). It encrypts nothing and Beanie stores no cipher: a field that MongoDB client-side encryption protects is a separate matter, and Beanie adds no rule for it.

What a model does with such a field is plain pydantic. The driver stores the ciphertext as `Binary` (subtype 6). A `str` field reads a stored `Binary` as text in pydantic's lax mode, but only when its bytes are valid UTF-8; any other bytes fail with `StoredDataError`. Real ciphertext is almost never valid text, so the usual result of reading a document without the keys is that error. To refuse every `Binary`, also the valid-text ones, declare the field `Field(strict=True)`: a stored `Binary` then fails with `StoredDataError` too.

A read-modify-save needs care. If a field that the driver encrypted was read as text (the bytes happened to be valid UTF-8) and you then call `save()`, the text is written back over the ciphertext and the encrypted value is gone. Do not save a document that was read without the keys: read it with the keys, or leave the field out with a `projection_model` and change the document with an update query (`update()`), not with `save()`.

## A free-form field: `Any`, `dict`, `list`

A `Sensitive` object that sits in an `Any` field, in a `dict[str, Any]`, in a `list[Any]` or in an `object` field is masked in the JSON dumps, like a declared field. It is not an error and it does not leak. `model_dump()` (python mode) still gives the object, whose `repr` is the mask.

```python
class Event(Document):
    name: str
    payload: dict[str, Any] = {}


event = Event(
    name="signup",
    payload={"email": Sensitive("ann@example.com"), "plan": "pro"},
)
event.model_dump_json()  # {"name": "signup", "payload": {"email": "[redacted]", "plan": "pro"}, ...}
```

What is not wrapped is not hidden. A plain value in a free-form field is written as it is, and so is a value that was read from the database or from JSON into such a field: nothing in a stored document says which keys were meant to be secret. Two ways to keep a value private:

```python
# 1. say it in the type: the field knows the keys
class Event(Document):
    payload: dict[str, Sensitive[str]] = {}

# 2. wrap the value yourself, when the shape is free
event.payload["token"] = Sensitive(token)
```

Beanie reads the wrapper back only for a declared field. A free-form field that comes back from the database holds plain values again, so wrap a value again before you dump it, or declare the type of the field.

## In the admin panel and in MCP

`Sensitive[T]` protects the object. The panel and the MCP server do not mask a field in an answer, do not rewrite a query and have no right to reveal a field: a role that may read a collection reads all its fields. To keep a field from a role, give the role the collections without sensitive data (`non_sensitive`, see below), or name only the collections it needs. The role form of the panel and `beanie admin role create --models MODULE` warn once when a role is granted on a collection with such fields. See [Admin](../batteries/admin.md) and [MCP](../batteries/mcp.md).

### The collections of a role: all, non-sensitive, selected

A role chooses its collections once, for the whole role, with a stored field: `all` (every collection), `non_sensitive` (every collection whose models hold no `Sensitive[T]` field) or `selected` (the collections it names, each by `Name` or `Prefix`). In the role form it is the dropdown Collections (All collections, All non-sensitive collections, Selected collections); in the command it is `beanie admin role create NAME --mode read-only --collections non-sensitive`; in Python it is `AccessRole(collections=Collections.NON_SENSITIVE, ...)`. A list of collections goes only with `selected` (and `selected` needs at least one): a list with `all` or `non_sensitive` is refused with a hint. The field holds ONE value for the whole role.

`non_sensitive` reaches a collection when no model of it has a `Sensitive[T]` field anywhere: not in its own fields, not in a nested model, not in a `list`, `dict`, `Optional` or union, not in a model that a `Link` or `BackLink` points at (as deep as the links go), and for a `View`, not in its source model (a view whose source is not a known model class counts as sensitive). A collection that no model describes counts as sensitive, so the mode does not reach it. The set is read from the models each time the panel or the MCP server builds the rights of a person, so a role loses a collection as soon as its model gets a `Sensitive[T]` field. A join (`$lookup`, `$unionWith`, `$graphLookup`, `$facet`) into a collection the role does not reach is refused like any read of it. The models are the ones the panel or the MCP server was given. 

A list of excluded collections (`exclude=[Prefix("payments_")]`, the box Excluded collections of the form) holds in every mode and always wins, also over the collections of another role of the same person. A role that excludes a collection, or that reaches only the collections without sensitive data, does not hold the full set of rights: it can be saved with every right, and it is no administrator: the administrator is only the built-in role `admin`.
