# Actions

An action is a method of your document class that Beanie runs automatically before or after an event, such as an insert or a delete. Use actions to fill in values, check rules or write an audit log.

## Write an action

Mark a method with `before_event` or `after_event` and name the events.

```python
from datetime import datetime, timezone

from beanie import Document
from beanie.actions import Insert, Replace, after_event, before_event


class Post(Document):
    title: str
    slug: str = ""
    created: datetime | None = None

    @before_event(Insert)
    def stamp(self):
        self.created = datetime.now(timezone.utc)

    @before_event(Insert, Replace)
    def make_slug(self):
        self.slug = self.title.lower().replace(" ", "-")
```

```python
post = await Post(title="Hello World").insert()
post.created   # set by the action
post.slug      # "hello-world"
```

- A `before_event` action runs before the operation. Changes it makes to the document are written.
- An `after_event` action runs after the operation.
- One method can listen to several events, as `make_slug` does.
- The method may be normal or `async`.

## Stop an operation

If a `before_event` action raises an error, the operation does not run and the error reaches your code.

```python
class Order(Document):
    total: float

    @before_event(Insert)
    def check(self):
        if self.total < 0:
            raise ValueError("total must not be negative")


await Order(total=-1).insert()   # ValueError, nothing is written
```

### Intercept hook errors

Pass `on_hook_error` (keyword-only, default `None`) to intercept exceptions raised by user-registered hooks without catching errors raised by Beanie, Pydantic validation, or MongoDB outside a hook:

```python
from beanie.exceptions import HookError

def wrap_hook_error(exc: Exception) -> BaseException:
    return HookError(
        f"a hook stopped the write ({type(exc).__name__})",
        hint="Check the application hook logs.",
    )

await Order(total=-1).insert(on_hook_error=wrap_hook_error)
```

When a hook raises an `Exception` (in either `Before` or `After` direction, sync, async, or parallel), Beanie calls `on_hook_error(exc)` and raises the returned exception `from exc` (if `on_hook_error` raises directly, that exception propagates; if it returns `exc` itself, `exc` propagates). Passing a non-callable value other than `None` raises `QueryError` before any hook runs or anything is written. `on_hook_error` is forwarded through all document write methods (`insert`, `create`, `insert_one`, `insert_many`, `save`, `replace`, `replace_many`, `save_changes`, `update`, `set`, `inc`, `current_date`, `delete`, `restore`, `validate_self`), `BulkWriter` queued writes, and linked-document cascades.

## After an event

```python
from beanie.actions import Delete


class Order(Document):
    total: float

    @after_event(Insert)
    async def notify(self):
        print(f"order {self.id} created")

    @before_event(Delete)
    async def keep_a_copy(self):
        print(f"deleting order {self.id}")
```

## Events

| Event | Name |
|---|---|
| Insert | `Insert` |
| Replace | `Replace` |
| Save | `Save` |
| Save changes | `SaveChanges` |
| Update | `Update` |
| Delete | `Delete` |
| Restore | `Restore` |
| Validation before a write | `ValidateOnSave` |

All names are in `beanie.actions`: `from beanie.actions import Insert, Replace, Save, SaveChanges, Update, Delete, Restore, ValidateOnSave`.

Each method fires these events. Where it says "before" and "after", an action of each kind runs in that order.

| Method | Events, in order |
|---|---|
| `insert()` | `ValidateOnSave`, `Insert` |
| `insert_many()` | `ValidateOnSave` for every document of the list (all of them first, nothing is written if one is bad), then the `before_event` actions of `Insert` of all documents, then the write, then the `after_event` actions. See [Inserting](insert.md#what-insert_many-and-a-writer-skip) |
| `save()` | `ValidateOnSave`, `Save` |
| `replace()` | `ValidateOnSave`, `Replace` |
| `save_changes()` | `ValidateOnSave`, `SaveChanges` |
| `set()`, `inc()`, `current_date()`, `update()` on a document | `Update` (side effects only: what the action changes in the object is not written, see [Update](update.md#actions-and-update-side-effects-only)) |
| `delete()` on a document | `Delete` |
| `delete()` on a [soft delete](soft-delete.md) document | `Delete` (no `Save`, even though the document is saved) |
| `restore()` on a document of a [soft delete](soft-delete.md) class | `Restore` (no `Save`, `SaveChanges` or `Update`, even though the document is saved). A document that is not deleted runs no event |
| `restore()` on a query | no hooks, see below |
| `refresh()` | no hooks: it reads the row and merges it in, nothing is validated or written |

The `ValidateOnSave` event always runs, and the check itself only runs when `validate_on_save` is on, see [On save validation](on-save-validation.md).

`save()` does not run the `Insert` actions, also when it inserts a new document (there is no public check whether `save()` inserted). If the document needs its Insert actions, call `insert()`.

### Every operation, one row each

The rows below name every event (before and after) that each call runs. "Before" actions run before the write, "after" actions after it. With a `bulk_writer` the before actions run when the operation is queued and the after actions when `commit()` applied it.

| Operation | Events, in order |
|---|---|
| `insert` | `ValidateOnSave`, `Insert` |
| `insert_many` | `ValidateOnSave` of every document, then `Insert` before of every document, then `Insert` after of every document |
| `save new` | `ValidateOnSave`, `Save` (not `Insert`) |
| `save existing` | `ValidateOnSave`, `Save` |
| `replace` | `ValidateOnSave`, `Replace` |
| `save_changes` | `ValidateOnSave`, `SaveChanges` |
| `update doc`, `set`, `inc` | `Update` |
| `delete plain`, `delete soft`, `delete soft hard=True` | `Delete` (a soft delete is a `Delete`, and so is the hard delete of a soft delete class) |
| `restore` | `Restore` |
| `replace_many` | `ValidateOnSave` of every document, then `Replace` before of every document, then `Replace` after of every document |
| `delete_all plain`, `delete_all soft`, `find().update`, `update_all`, `find().delete`, `find().delete soft`, `find().restore` | none: the work happens in the database and no document is loaded |
| `refresh` | none |
| `find_one().replace_one` | none: the new document is written and no action runs |
| `find().upsert`, `find_one().upsert` | when nothing matched: `ValidateOnSave`, `Insert` of the `on_insert` document, as `insert`; when a row matched: none |
| `insert WRITE cascade (linked stored)` | the owner: `ValidateOnSave`, then `Insert` before and after; the stored linked document is not written and runs no action |
| `insert WRITE cascade (linked new)` | as above, but a new linked document runs `ValidateOnSave` and `Insert` (and no other event) |
| `delete DELETE_LINKS`, `soft delete DELETE_LINKS` | `Delete` before of the owner, then `Delete` of the linked document (before and after), then `Delete` after of the owner; the same order for a soft delete |
| `save WRITE cascade` | the owner `ValidateOnSave` and `Save` before; the linked document `ValidateOnSave` and `Insert` (a new linked document; before and after); then `Save` after of the owner |
| `insert_many WRITE` | as the insert cascade: the owner `ValidateOnSave` and `Insert` before; the linked document `ValidateOnSave` and `Insert` (before and after); then `Insert` after of the owner |
| `replace WRITE cascade` | the owner `ValidateOnSave` and `Replace` before; the linked document `ValidateOnSave` and `Replace` (before and after); then `Replace` after of the owner |
| `restore RESTORE_LINKS` | `Restore` before of the owner, then `Restore` of the linked document (before and after), then `Restore` after of the owner |
| `W insert_one`, `W insert_many`, `W save`, `W replace` | `ValidateOnSave` and the before actions at queueing; the after actions at `commit()` |
| `W save_changes`, `W replace_many` | `ValidateOnSave` (all documents first for `replace_many`) and the before actions of `SaveChanges` or `Replace` at queueing; the after actions at `commit()` |
| `W restore`, `W update doc`, `W delete`, `W soft delete` | the before actions of `Restore`, `Update` or `Delete` at queueing; the after actions at `commit()` |
| `W insert WRITE cascade` | `ValidateOnSave` and `Insert` before of the owner and of the linked document at queueing; `Insert` after of the linked document and of the owner at `commit()` |
| `W find().update`, `W find().delete` | none |

In the first column `W` stands for a call with a `bulk_writer`.

These calls do not run actions:

- updates, deletes and restores on a query, such as `Post.find(...).update(...)`, `Post.find(...).delete()` and `Post.find(..., with_deleted=True).restore()`: the work happens in the database and no document is loaded.
- `replace_one()` of a `find_one()` query: it writes the new document and runs no action.

## Order of actions

Actions of one event run one by one, in the order they are declared in the class body. A parent class goes first. Sync and async actions are mixed in the same order, and each one finishes before the next one starts.

```python
class Order(Document):
    @before_event(Insert)
    async def check_stock(self): ...   # runs first

    @before_event(Insert)
    async def reserve(self): ...       # starts when check_stock is done
```

Async actions that do not depend on each other can run together. Mark them with `parallel=True`.

```python
class Order(Document):
    @before_event(Insert, parallel=True)
    async def notify_a(self): ...

    @before_event(Insert, parallel=True)
    async def notify_b(self): ...      # runs together with notify_a

    @before_event(Insert)
    async def finish(self): ...        # starts after both are done
```

Parallel actions that are declared next to each other form a group. Any other action waits for the group before it, and the group waits for the actions declared before it. `parallel=True` on a sync function is a `ModelError`: only an async action can run in a group. When members of a group fail, every member still runs to the end, the actions after the group do not run, and the first error in declaration order is raised with the other failures attached as notes (`error.__notes__`).

## Skip actions

The direction is an `ActionDirections` member (`beanie.actions.ActionDirections`, `Before` and `After` are its two values) and the event of an action is an `EventTypes` member (`beanie.actions.EventTypes`: `INSERT`, `REPLACE`, `SAVE`, `SAVE_CHANGES`, `VALIDATE_ON_SAVE`, `DELETE`, `UPDATE`, `RESTORE`); both are the types that stand in the signatures that take `skip_actions=` and `before_event` / `after_event`.

Pass `skip_actions` to leave out some actions for one call. Give a direction, a method name, or both.

```python
from beanie.actions import Before

await post.replace(skip_actions=[Before])          # no "before" actions
await post.replace(skip_actions=["make_slug"])     # not this one
```

`skip_actions` works on `insert()`, `insert_one()`, `create()`, `insert_many()`, `save()`, `replace()`, `replace_many()`, `save_changes()`, `delete()`, `restore()`, `set()`, `inc()`, `current_date()`, `update()` and `validate_self()` of a document class. It is a list, tuple, set or frozenset: a direction can also be written as a string inside it, `["BEFORE"]` or `["AFTER"]`, but a bare string (`skip_actions="BEFORE"`) or an item that is neither a direction nor a name is a `QueryError`. `skip_actions` and `skip_actions_on` go by keyword only, as every setting does (see [Call forms](call-forms.md)): a position is a `TypeError`. The skip reaches the `ValidateOnSave` actions of the call too.

A name in the list must be the name of an action of the class of the document that is written (any event, before or after; `insert_many()` and `replace_many()` check each document of the list against its own class). Any other name, a typo or `"before"` in lower case for example, is a `QueryError` that lists the actions of the class, and nothing is written and no action runs:

```python
await post.replace(skip_actions=["make_slg"])
# QueryError: skip_actions names 'make_slg', which is neither a direction nor a hook of Post
# hint: Pass Before, After or the name of a hook of Post: make_slug.
```

A class without actions takes `Before` and `After` only (hint: `Pass Before or After: Post has no hooks to name.`). A name that only a linked document's class has is a `QueryError` too, because a name skips the action of the owner only.

### Skip actions of linked documents

When a call writes or deletes the linked documents too (`link_rule=WriteRules.WRITE` or `DeleteRules.DELETE_LINKS`), every linked document that is written runs its own actions (an insert does not write a stored one, see [Relations](relations.md#what-an-insert-writes)). `skip_actions` is for the document you call the method on (the owner). `skip_actions_on` chooses where the skip reaches:

| Call | What is skipped |
|---|---|
| `skip_actions=[Before]` | the chosen actions of the owner; the linked documents run theirs |
| `skip_actions_on=SkipActionsOn.OWNER` | all actions of the owner; the linked documents run theirs |
| `skip_actions_on=SkipActionsOn.OWNER_AND_LINKS` | all actions of the owner and of the linked documents at any depth |
| `skip_actions=[...]` with `skip_actions_on=...` | `QueryError`: say either which actions or where, never both |

The two parameters are never given together, `OWNER` and an empty list included: `skip_actions` lists the directions or hook names to skip on the owner, `skip_actions_on` skips all actions of the owner (`OWNER`) or of the owner and the linked documents (`OWNER_AND_LINKS`). Only `None` means "not given". An empty list is an answer too, "skip nothing":

```python
await post.save(skip_actions=[Before])  # the listed actions of the owner
await post.save(skip_actions_on=SkipActionsOn.OWNER)  # no action runs
await post.save(
    skip_actions=[], skip_actions_on=SkipActionsOn.OWNER
)  # QueryError: use one
```

`skip_actions_on` takes a `SkipActionsOn` member only. A string, also `"OWNER"` or `"OWNER_AND_LINKS"`, and any other value is a `QueryError` (hint: `Pass SkipActionsOn.OWNER or SkipActionsOn.OWNER_AND_LINKS.`) and nothing is written. A name in the list skips the action with that name on the owner, not on the linked documents. The same rules hold for `insert()`, `create()`, `insert_one()`, `insert_many()`, `replace()`, `replace_many()`, `save()`, `save_changes()`, `update()`, `set()`, `inc()`, `current_date()`, `delete()` (with or without `hard=True`), `restore()`, and for the soft `delete()` of a class with `use_soft_delete`. `update()` and its helpers write no linked document, so `OWNER_AND_LINKS` skips the same as `OWNER` there. `save_changes()` writes no linked documents, so `OWNER_AND_LINKS` skips no more than `OWNER` there.

```python
from beanie.fields import DeleteRules, WriteRules
from beanie.actions import SkipActionsOn

# no actions at all, on the house and on every linked document
await house.save(
    link_rule=WriteRules.WRITE,
    skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
)
```

Which actions belong to which method: `save()` runs the Save actions of the owner (not the Update actions), `save_changes()` the SaveChanges actions. `replace()` runs Replace, `delete()` runs Delete, with or without `hard=True`, `restore()` runs Restore. A linked document that has no id yet is inserted and runs its Insert actions only. A linked document of a soft delete class that is marked deleted already is left out of a `delete()` cascade in every mode: nothing is written for it and none of its actions run. `delete(hard=True)` removes it for good and runs its `Delete` actions, unless `OWNER_AND_LINKS` skips them.

## After actions with linked documents

With `link_rule=WriteRules.WRITE` on `insert()`, `save()` and `replace()`, the `after` actions follow the writes: first those of the linked documents, the one of the owner last, when all the links are written. A back link is written after the owner.

This is not a two-phase run. The `after` actions of a linked document run when that document is written, not when the whole call is done. The linked documents of a list may be written at the same time, but all their `before` actions run first, in the order of the list, and then their `after` actions, in the order of the list, the same every time. Two things follow:

- when an `after` action of a linked document runs, the owner is not written yet, so do not read the owner from the database there;
- when the owner write fails, the linked documents have already run their `after` actions and stay written (see [Non-atomic & multi-document operations](multi-doc-atomicity.md#linked-documents)).

A delete with `DeleteRules.DELETE_LINKS` and a `restore()` with `RestoreRules.RESTORE_LINKS` have one order, also for a soft delete: the `before` action of the owner, then the `before` and `after` actions of the linked documents (in the order of the list), then the `after` action of the owner. A linked document is a self-contained object: its own method runs with its own actions, and the owner does not control when they run inside its call.

## With a bulk writer

A call that is given a bulk writer (`BulkWriter`, see [Insert](insert.md)) only queues the write. The `before` actions run at the call. Everything that says "the write is done" waits until the database has applied the operation, once for each operation and in the order of the queue:

1. the document counts as saved at its present values (`beanie_state`),
2. its stored files are flushed or released,
3. its new revision is put on the object,
4. the `after` actions run (the `Update` actions too, for `update()`, `set()` and `inc()` on a document).

```python
async with BulkWriter() as writer:
    await Post.insert_one(post, bulk_writer=writer)
    # the before actions have run, the after actions have not
# the block ended: the writer committed, the after actions have run
```

If the commit fails, nothing of this runs for an operation that the database did not apply. Those operations stay in the writer, and a second `commit()` sends them and does the work for them once. An error of an `after` action reaches the code that calls `commit()` or leaves the `async with` block. For one operation the saved state and the new revision in memory are set first, so they match the row even if something fails; then three steps run one after the other: the file work, the `Update` actions and the actions of the event. A step runs also when an earlier step failed. Inside one step the actions of one event stop at the first error: an action after the failing one does not run, as in a call without a writer, except the members of a parallel group, which all run. The first error of the steps is raised and the errors of the other steps are notes on it (`error.__notes__`).

## Marks on an action

`before_event`, `after_event`, `before_field_change` and `register_action` only mark the method and give it back, the same function; `init_beanie()` registers it. For `before_field_change` the hook asks, when its turn comes, whether a named field changed, so calling the method yourself runs it. The events are the names `Insert`, `Replace`, `Save`, ... (never a string such as `"INSERT"`), or a list, tuple or set of them; the direction of `register_action` is `Before` or `After`, not a string. A string is a `ModelError` with a hint. A function is either a before action or an after action: a second mark decorator on it, or a value that is not an event, raises `ModelError` when the class body is built.

`register_action` is the general form of the other two; it is public in `beanie.actions`:

```python
from beanie.actions import After, Insert, Save, register_action


class Order(Document):
    @register_action((Insert, Save), After)
    async def notify(self) -> None: ...
```

`parallel` is a keyword argument: `register_action((Insert,), After, parallel=True)`.

## Actions in child classes

An action on a parent class also runs for its children, and `self` has the class of the child. See [Inheritance](inheritance.md).

## Run only when a field changed

`before_field_change` runs a method only if one of the named fields changed since the document was loaded or saved. Use it for derived values.

```python
from beanie import Document, DocumentConfig
from beanie.actions import before_field_change


class Page(Document):
    title: str
    slug: str = ""

    @before_field_change("title")
    def refresh_slug(self):
        self.slug = self.title.lower()

    beanie_config = DocumentConfig(use_state_management=True)
```

```python
page = await Page(title="Abc").insert()  # runs: slug is "abc"

page = await Page.get(page.id)
page.slug = "x"
await page.save_changes()  # does not run, "title" is the same

page.title = "Def"
await page.save_changes()  # runs: slug is "def"
```

- It listens to `insert()`, `replace()`, `save()` and `save_changes()`. It does not run for `update()` or for updates on a query, because those do not load the document.
- It needs [state management](state-management.md). Without it, Beanie cannot see what changed, so the method runs on every write, and `init_beanie()` warns you.
- A change inside a nested value counts as a change of the field that holds it.
