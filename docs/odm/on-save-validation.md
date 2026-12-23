# On save validation

Pydantic validates the data when you create an object. It does not validate when you change a field later. So code like this is legal Python:

```python
user.age = "not a number"
```

Without extra care, Beanie writes this value to the database. On save validation closes that gap. Beanie validates the whole document again right before every write.

## Turn it on

Set `validate_on_save = True` in `Settings`.

```python
from pydantic import ValidationError, field_validator

from beanie import Document, DocumentConfig


class User(Document):
    age: int
    name: str

    @field_validator("name")
    @classmethod
    def not_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name must not be empty")
        return value

    beanie_config = DocumentConfig(validate_on_save=True)
```

## What happens

```python
user = await User(age=1, name="Ann").insert()

user.age = "not a number"
try:
    await user.save()
except ValidationError:
    print("not saved")
```

Beanie raises `ValidationError` and writes nothing. The database still holds `age = 1`. Your own validators run too, so an empty `name` fails in the same way.

## Without it

Without `validate_on_save`, the same code writes the bad value into the database first. Only then does Beanie fail to read the result and raise `ValidationError`. The bad value stays in the database. Turn the setting on for any model where you assign fields after creation.

## Which methods validate

These methods validate the document before they write: `insert()`, `create()`, `insert_one()`, `insert_many()`, `save()`, `replace()`, `replace_many()`, `save_changes()`, link cascades, and `validate_self()`.

```python
user.age = "x"
await user.replace()        # ValidationError, nothing written
```

`insert()` validates too, so a document built without validation is caught:

```python
await User.model_construct(age="bad", name="n").insert()   # ValidationError
```

## What is not validated

Update operators are written as you give them, because Beanie does not know the new document yet. This applies to `update()`, `set()`, `inc()`, and `current_date()` on a document, and to updates on a query.

```python
await user.update({"$set": {"age": "bad"}})
# ValidationError, but "bad" is already in the database
```

Make sure the values in operators have the right type.

## Another way: check on assignment

Pydantic can validate on every assignment. It raises the error at the line that sets the field, before any save:

```python
from pydantic import ConfigDict


class Account(Document):
    age: int

    model_config = ConfigDict(validate_assignment=True)


account = await Account(age=1).insert()
account.age = "x"     # ValidationError right here
```

You can use both: `validate_assignment` for early errors and `validate_on_save` as a last check.

A class with `use_revision` works with it: the check keeps the revision of the object, and a field with `Field(exclude=True)` keeps its value.

## Actions

Validation runs as the `ValidateOnSave` event, before the write. You can attach your own action to it, see [Actions](actions.md).
