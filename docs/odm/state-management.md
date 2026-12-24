# State management

With state management, a document remembers its values from the last time it was loaded or saved. You can ask what changed, undo changes, and save only the changed fields.

The classes of the document layer live in `beanie.documents`: `Document` and `View` (also exported by `beanie`), `DocumentState` (the type of `beanie_state`), `MergeStrategy` and `ViewChange`.

## Turn it on

Set `use_state_management = True` in `Settings`.

```python
from pydantic import BaseModel

from beanie import Document, DocumentConfig


class Inner(BaseModel):
    num: int
    label: str = "x"


class Item(Document):
    name: str
    price: float
    inner: Inner
    tags: list[str] = []

    beanie_config = DocumentConfig(use_state_management=True)
```

The state lives in `item.beanie_state`. If state management is off, every method and property of the state that reads or compares the saved state raises `StateManagementOffError`, including `saved_state`, `snapshot()` and `changed_paths()`. `lifecycle`, `origin` and the properties that give the deletion time and the revision id do not raise. A state that has no document (a copy or an unpickled state taken alone) cannot tell whether state management is on, so it does not raise this error.

## See what changed

```python
item = await Item(name="a", price=1, inner=Inner(num=1)).insert()
state = item.beanie_state

state.is_changed          # False

item.price = 2
item.inner.num = 5
item.tags.append("t")

state.is_changed          # True
state.changes()
# {"price": 2, "inner.num": 5, "tags": ["t"]}
```

The state keeps its document alive, so a chain such as `(await Item.get(item_id)).beanie_state.is_changed` works with a document you do not keep in a variable. A state that was copied or unpickled alone has no document and raises `DocumentGoneError`.

`beanie_state.changes()` returns the changed fields. A change inside a nested model has a dotted name, such as `inner.num`. For a list, you get the whole new list. The values are the values of the fields, the Python objects your model holds (`Decimal("2")`, the enum member, the `UUID`, a `set`), not the forms MongoDB stores them in; the names are the stored names (the alias of a field, if it has one). Where a value is a nested model inside a dict or a list (a model added under a new key, or an item of a list that changed), or a dict key that is not text (`ints.2` for a `dict[int, int]`), the change is given in the stored form of that value, as the database holds it; a change of a plain value in the same dict (`inners.a.n`) is a field value.

`beanie_state.changed_paths(paths)` asks about some fields only. Give it a list of dotted names; it returns the ones that hold a different value now than at the last load or save, with the strings you passed in. The first part of each name must be a field of the model (its name or its alias); a single string, an item that is not a string or an unknown name raises `UsageError`. For an unknown name the message ends with "Did you mean ...?" when a field is close, and the hint says to start the path with the name of a field; for a single string the hint says to pass a list, for an item that is not a string to write each path as text. A field that became `None` is a change. It returns `None` when there is nothing to compare with (the document was never saved or loaded):

```python
state.changed_paths(["price", "name"])  # {"price"}
state.changed_paths(["inner.num"])  # {"inner.num"}
state.changed_paths(
    ["nmae"]
)  # UsageError: Item has no field 'nmae'; did you mean 'name'? ...
```

`state.saved_state` gives you the values from the last load or save as a dictionary:

```python
state.saved_state["price"]   # 1
```

### `saved_state` is a read-only copy

Beanie keeps the saved values in a compact native form, not as a dictionary. Each time you read `state.saved_state` you get a new dictionary built from it. Reading is fine. The copy is read-only: every action that would change it raises `SnapshotChangeError` (a `BeanieError`), because a change would not change the state of the document:

```python
state.saved_state["price"] = 5
# SnapshotChangeError: beanie_state.saved_state is a copy of the snapshot that
# Beanie keeps, and it is read-only ...
```

The same holds for the dictionaries and lists inside it, and for every action that changes them: `update`, `pop`, `setdefault`, `clear`, `append`, `sort` and the others, and the in-place operators (`|=` on a dictionary, `+=` and `*=` on a list). `previous_saved_state` works the same way. Assigning to it, `state.saved_state = {...}`, raises `SnapshotAssignmentError` (a `BeanieError` and also an `AttributeError`). To change what counts as saved, call `state.snapshot()` (take the current values as the saved state) or `rollback()` (put the saved values back into the document).

When you need a dictionary you can change, copy it: `dict(state.saved_state)`, `copy.copy(...)` and `copy.deepcopy(...)` give plain dictionaries and lists (the nested ones too, with `deepcopy`).

`beanie_state` itself cannot be hashed: `hash(doc.beanie_state)` raises `TypeError`, so it cannot go into a set or be a dictionary key. It compares by value and changes with the document, so a hash would not stay the same. Use the document `id` as the key.

One small difference from the old plain dictionary: an `_id` in the copy is a plain `bson.ObjectId`. Values of type `bson.Int64` are preserved as `bson.Int64`.

### The saved state is what was written

The state is saved right after the write, before the `after_event` hooks run. This holds for `insert()`, `replace()`, `save()`, `save_changes()` and `update()`. A field that an after-hook changes is not in the database, so it shows up as a change:

```python
class Item(Document):
    tag: str = ""

    @after_event(Update)
    def mark(self):
        self.tag = "seen"

    beanie_config = DocumentConfig(use_state_management=True)


await item.set({"name": "b"})
item.beanie_state.changes()   # {"tag": "seen"}
```

A value counts as changed when its stored form changes, not its Python form. `1` and `1.0` differ (int and double), `Decimal("1.0")` and `Decimal("1.00")` differ, a float and a Decimal differ. A tuple and a list, an enum member and its value, or an `ObjectId` and a `PydanticObjectId` are the same in the database and are not a change. The same rule finds what a `before_event(Update)` hook changed.

Inside a MongoDB transaction, `use_state_management` and `use_revision` still update the in-memory saved snapshot, `beanie_state.revision_id`, and `lifecycle` when `save()` or `save_changes()` returns, before the transaction commits. If the transaction rolls back or retries, reusing the same object causes `save_changes()` to skip the write or `save()` to fail with `RevisionConflictError`. Fetch documents inside `session.with_transaction(callback)` so each retry reads fresh state, or call `await doc.sync()` (or `await doc.refresh()`) in the `except:` block after an aborted manual transaction. See [Rolled-back and retried transactions](transactions.md#rolled-back-and-retried-transactions).

## Save only the changes

`save_changes()` sends only the changed fields to the database.

```python
await item.save_changes()

state.is_changed          # False, the new values are now the saved state
```

If nothing changed (`state.is_changed` is `False`), `save_changes()` does nothing: it sends no request, runs no `before_event(SaveChanges)` or `after_event(SaveChanges)` hook, runs no `validate_on_save` check and no `ValidateOnSave` hook, and returns `None`. `state.has_pending_write` tells you before the call whether `save_changes()` would send an update: it is `False` for a document that did not change, and also when the only difference is a `None` that was never stored.

## Undo changes

`rollback()` sets the document back to its saved values. It works for fields with an alias and for nested models too. A field with `exclude=True` is not saved with the document, so `rollback()` leaves it as it is. A link you have fetched stays fetched when the saved value points to the same document, and a loaded back link list stays loaded; `refresh()` and `update()` keep them the same way.

```python
item.name = "b"
state.rollback()
item.name                 # "a"
```

## Keep the previous state

Set `state_management_save_previous = True` to also keep the values from before the last save. You can then ask what the last save changed.

```python
class Counter(Document):
    n: int

    beanie_config = DocumentConfig(
        use_state_management=True,
        state_management_save_previous=True,
    )
```

```python
counter = await Counter(n=1).insert()
counter.n = 2
await counter.save_changes()

counter.beanie_state.has_changed  # True
counter.beanie_state.previous_changes()  # {"n": 2}
counter.beanie_state.previous_saved_state  # the values before the save (a copy, like `saved_state`)
```

A write moves these snapshots back only when there was something to save. `save()`, `replace()` and `refresh()` with nothing to save (the document equals the saved state, and no action changed a field) leave both snapshots as they are, so `beanie_state.previous_changes()` still shows the last real change. If an action changes a field during the write, there is something to save and the snapshots move. After the first `insert()` there is no previous snapshot yet, `previous_saved_state` is `None`.

Without this setting, `beanie_state.previous_changes()` and `has_changed` raise `StatePreviousOffError`, a kind of `StateManagementOffError`; `previous_saved_state` is `None`.

### A field that became `None`

A field that became `None` is named in the changes, also when the class has `keep_nulls = False` (the stored document leaves such a field out). `beanie_state.changes()` and `beanie_state.previous_changes()` give the name with the value `None`:

```python
class Note(Document):
    text: str | None = None
    title: str = "x"

    beanie_config = DocumentConfig(
        use_state_management=True,
        state_management_save_previous=True,
        keep_nulls=False,
    )
```

```python
note = await Note(text="a").insert()
note.text = None
note.beanie_state.changes()   # {"text": None}
await note.save_changes()
note.beanie_state.previous_changes()   # {"text": None}
```

Only the fields that changed are listed. A nested field has a dotted name (`inner.num`), a model that became `None` is one name, a list is given whole, and a key removed from a dict field is named as `None` (`data.key`). The names of the fields that became `None` come after the names of the other changes. The write to the database is not changed: `save_changes()` removes the field from the stored document.

With `keep_nulls = False` a field that is left out of the stored document comes back as its default when the document is read. Give such a field `None` as its default, as `text` above, or its value after `save_changes()` or a reload is the default and not `None`.

After `save_changes()` the object holds what a reload would give, with one exception: a field with `Field(exclude=True)` is not stored (also inside a nested model, a list or tuple item, a dict value, a set member or a frozen model), and every write (`insert()`, `save()`, `save_changes()`, `update()`, `replace()`) keeps the value your object holds for it, while a reload gives the default. A set member is matched with its stored form, so with `validate_on_save` two members that differ only in an excluded value are one member after a write (and which of the two excluded values stays is not defined). Without `validate_on_save` the object keeps both members, and the stored array holds two equal entries (with it: one member, one entry). A `None` that is not written comes back as its default after `save_changes()`. `save()` and `insert()` do not reload the object: a `None` that was not written stays in the object until the next `save_changes()` or reload, and a reload gives the default.

### Anti-pattern: `keep_nulls = False` with a default that is not `None`

Do not combine `keep_nulls = False` with a field that may be `None` and has a default other than `None`. The stored document leaves the field out, and a field that is missing in the stored document is filled with its default. So the value you set is lost, without an error:

```python
class Off(Document):
    a: int | None = 1
    c: int | None = 2

    beanie_config = DocumentConfig(
        use_state_management=True,
        state_management_save_previous=True,
        keep_nulls=False,
    )
```

```python
doc = await Off().insert()
doc.a = None
await doc.save_changes()
doc.a   # 1, not None
```

The document after `save_changes()` is what a new read of it gives, so the field is `1` again. It is also why `beanie_state.previous_changes()` cannot name `a` here: both snapshots hold `a: 1`. Beanie keeps this behavior on purpose. Do one of these instead:

- give the field `None` as its default (`a: int | None = None`), so that a field that is left out of the stored document reads as `None`;
- keep the default of the field and use `keep_nulls = True`, so that the `None` is stored and read back;
- make the field not optional (`a: int = 1`) if `None` is not a value you want.

## Changes of nested objects

By default, the changes inside a nested model are reported with dotted names, and `save_changes()` updates only that field. With `state_management_replace_objects = True`, the whole nested object is reported and written instead:

```python
class Order(Document):
    inner: Inner

    beanie_config = DocumentConfig(
        use_state_management=True,
        state_management_replace_objects=True,
    )


order = await Order(inner=Inner(num=1)).insert()
order.inner.num = 2
order.beanie_state.changes()
# {"inner": {"num": 2, "label": "x"}}
```

A key removed from a nested dict is named as `None` at its dotted path, one name for each removed key, in the default mode and with `keep_nulls = False` alike. A deleted extra field is named the same way (`{"foo": None}`), not by listing the whole document. With `state_management_replace_objects = True` the whole object stays the answer. The write is not changed: a set of dotted names cannot remove a key from the stored document, so `save_changes()` writes the whole new dict.

```python
doc.data = {"a": 1}       # was {"a": 1, "b": 2}
doc.beanie_state.changes()
# {"data.b": None}
```

## Update and set

`set()`, `inc()` and `update()` on a document write the change at once and update the saved state. Afterwards `beanie_state.is_changed` is `False`. A document with unsaved changes is refused: all three raise `UsageError` ("the document has unsaved changes, update() would lose them") with the hint "Call save_changes() first, then update().", and the unsaved edit stays on the object.

## Get fresh data: refresh

`refresh()` loads the document from the database again. If someone changed it in the meantime, you see the new values.

```python
await item.refresh()
```

By default the database wins, and your unsaved changes are lost. To keep your unsaved changes on top of the fresh data, use the local strategy. It needs state management: without it `refresh()` raises `StateManagementOffError`.

```python
from beanie.documents import MergeStrategy

item.name = "mine"
await item.refresh(merge_strategy=MergeStrategy.LOCAL)
item.name       # "mine", other fields come from the database
```

`merge_strategy` takes the members of `MergeStrategy` only, in `refresh()` (and the deprecated Beanie 2 alias `sync()`); a string, also `"local"`, raises `UpdateError` before the database is read.

After a `refresh()` the saved state is the one of the database, so `beanie_state.is_changed` and `beanie_state.changes()` list only your own unsaved changes. After a plain `refresh()` nothing is changed, after `refresh(merge_strategy=MergeStrategy.LOCAL)` only the fields you had changed are. A nested model stays a model, and a key you removed from a dict stays removed. If a stored key cannot take your local value (the model has no such field, the field is frozen, or the value fails validation), `refresh(merge_strategy=MergeStrategy.LOCAL)` raises `ApplyChangesError` with the original error chained as its cause, and the document is not touched. `ApplyChangesError` is a `StateError`, not a `ValueError`.

## Where a document is: lifecycle and origin

`document.beanie_state.lifecycle` is a `Lifecycle` member (`beanie.documents.Lifecycle`): `NEW` (not in the database as far as Beanie knows), `QUEUED` (handed to a bulk writer, not applied yet), `STORED`, `MARKED` (stored and marked as deleted) or `REMOVED`. `document.beanie_state.origin` is an `Origin` member (`beanie.documents.Origin`): `BUILT` (made by your code) or `LOADED` (parsed from a row of the database). They change after the database has answered, never before. If a write fails with an unknown outcome (such as a network error or timeout), the lifecycle does not change: a `NEW` document stays `NEW` (and `delete()` is refused until its state is known); call `refresh()` or `get(document.id)` to check whether the row landed in the database.

## Other names of `beanie_state`

These names are on `beanie_state` and are explained on their own pages:

- `beanie_state.revision_id`: the revision of the document, see [revision](revision.md).
- `beanie_state.deleted_at`: the deletion mark of a soft-deleted document, and on the class the key to filter on, see [soft delete](soft-delete.md).
- `beanie_state.has_pending_write`: see "Save only the changes" above and [names of a model](names-of-a-model.md).
- `StateNotSavedError`: raised when a method needs a saved state and the document was never saved or loaded, see [errors](errors.md).

## Old methods

The methods `is_changed`, `has_changed`, `get_changes()`, `get_previous_changes()`, `get_saved_state()`, `get_previous_saved_state()`, and `rollback()` on the document itself are deprecated. Use their `beanie_state` equivalents (`is_changed`, `has_changed`, `changes()`, `previous_changes()`, `saved_state`, `previous_saved_state`, and `rollback()`), as on this page.

## Actions

State management also lets an [action](actions.md) run only when a field changed, with `before_field_change`.
