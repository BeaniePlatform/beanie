# The form of a call

One rule covers the whole public API: **data go by position, every setting goes by name.**

Data are what the call works on: the document, the conditions of a query, the models of `init_beanie`. Settings are what changes how it works: `session`, `bulk_writer`, `link_rule`, `skip_actions`, `skip_actions_on`, `ignore_revision`, `with_deleted`, `hard`, `fetch_links`, `skip_indexes` and the like. A setting is written with its name, after a `*` in the signature:

```python
async def save(self, *, session=None, link_rule=..., ignore_revision=False, ...)
```

The models and the examples of this page are run by a test.

```python models
from beanie import Document, DocumentConfig, init_beanie


class Note(Document):
    text: str

    beanie_config = DocumentConfig(name="call_forms_page_notes")
```

## Data by position, settings by name

```python run
await Note(text="first").insert()

# the conditions are data: by position
found = await Note.find(Note.text == "first").to_list()
assert len(found) == 1

# a setting has its name
await found[0].save(session=None, skip_actions=[])
await found[0].delete(session=None)
assert await Note.count() == 0
```

`init_beanie` takes the two data, the database and the models, by position. Everything else, the connection string included, goes by name:

```python run
await init_beanie(
    Note.get_pymongo_collection().database, [Note], skip_indexes=True
)
```

## A setting by position is a `TypeError`

A setting in a position never means something else by chance. `doc.replace(session)` used to put the session into `ignore_revision` and switch the revision check off without a word. Now it stops:

```python run
note = await Note(text="x").insert()
for call in (
    lambda: note.replace(True),
    lambda: note.save(None),
    lambda: note.delete(None),
):
    try:
        await call()
    except TypeError:
        pass
    else:
        raise AssertionError("a setting by position must be a TypeError")
```

## No flag by position

A `bool` is always by name: `Note.find(..., fetch_links=True)`, not `Note.find(..., True)`. Read at the call site, a bare `True` says nothing.

One named exception: the flag that is the value of an operator reads naturally by position, so `Exists(Note.text, False)` stays as it is. Any other exception needs its own reason in the test.

```python run
from beanie.operators import Exists

assert Exists(Note.text, False) == {"text": {"$exists": False}}
```

## `**` in a signature

Three kinds are allowed:

- `**pymongo_kwargs`: the keyword arguments are forwarded freely to PyMongo without a hardcoded list of driver option names, so Beanie stays compatible with current and future MongoDB and PyMongo versions. If PyMongo or the server refuses an argument, Beanie wraps the refusal in `QueryError` with the original exception as `__cause__`.
- `**name` as data, named for what it holds: `ElemMatch("prices", gt=1)` takes `**conditions`.
- the keyword arguments handed on to one named function: `beanie_lifespan(...)` takes `**init_options` and gives them to `init_beanie`.

A bag of options with a vague name (`**options`, `**kwargs`) is not allowed: a misspelled setting would be dropped without a word. Every other setting is a named parameter, and an unknown name is a `TypeError`:

```python run
from beanie.executors.migrate import MigrationSettings

try:
    MigrationSettings(
        connection_string="mongodb://x",
        database="d",
        out=".",
        use_transactions=False,
    )
except TypeError:
    pass
else:
    raise AssertionError("an unknown setting must be a TypeError")
```

