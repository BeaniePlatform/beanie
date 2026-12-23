# Updating

There are three ways to change documents:

- replace a whole document with `save()` or `replace()`,
- change some fields of one document with `set()`, `inc()` and `update()`,
- change many documents with one query.

The examples use this model:

```python
from beanie import Document


class Product(Document):
    name: str
    price: float
    stock: int = 0
    tags: list[str] = []
```

## Replace a document

Change the object, then save it. `save()` writes the whole document over the stored row. If the document is not in the database yet, it is inserted.

```python
product = await Product.find_one(Product.name == "Tony's")
product.price = 6.5
await product.save()
```

`replace()` writes the whole document in the same way, but it never inserts. Both `save()` and `replace()` replace the row, so a key of the stored row that the model does not declare (written by another program) is removed, and with `keep_nulls = False` a field that is `None` is left out of the row. Both `save()` and `replace()` hand the driver arguments of a replace (`comment`, `let`, `bypass_document_validation`, ...) to the driver, as `save(comment="nightly")` or `replace(comment="nightly")` (also when `save()` inserts a new document); a name that call does not take is a `QueryError` before any action runs, and `on_conflict` is refused. After either call the row holds exactly the fields of the model. This includes a key that another program wrote between your read and your `save()`: it is removed too. When two programs write the same row, use `use_revision` (see [Revision](revision.md)) or `update()`, which sends only the fields you name. On a document that was not saved yet it raises `MissingIdError` (also `ValueError`). `save_changes()` writes only the fields that changed. It needs [state management](state-management.md), otherwise it raises `StateManagementOffError`.

`save()` and `replace()` do not reload the document from MongoDB, so field values in memory are left unchanged. `save_changes()` reloads from MongoDB (unless queued on a `BulkWriter`), so the object reflects what MongoDB returned; see [In-memory values after a write](defining-a-document.md#in-memory-values-after-a-write).

### Linked documents and actions

With a `bulk_writer`, `save()` and `replace()` queue the whole cascade when they are called, and `commit()` writes it. See [Linked documents with a writer](insert.md#linked-documents-with-a-writer).

With `link_rule=WriteRules.WRITE`, `save()` and `replace()` write the loaded linked documents too, and each of them runs its own [actions](actions.md). To skip actions, use `skip_actions` for your document and `skip_actions_on` for the linked ones:

```python
from beanie.actions import SkipActionsOn
from beanie.fields import WriteRules

# no action of the product; the linked documents run theirs
await product.save(
    link_rule=WriteRules.WRITE, skip_actions_on=SkipActionsOn.OWNER
)

# no action of the product and none of the linked documents
await product.replace(
    link_rule=WriteRules.WRITE,
    skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
)
```

`save()` runs the Save actions of your document (not the Update actions). The rules are the same as for [inserting](insert.md#skip-actions).

## Change fields of one document

Use these methods when you want to change fields without writing the whole document. They update the database and also the object you call them on.

```python
await product.set({Product.price: 6.5})
await product.inc({Product.stock: 2})
```

They return the document. For other changes, use `update()` with update operators:

```python
from beanie.operators import Inc, Push, Set

await product.update(Push({Product.tags: "new"}))
await product.update(Set({Product.price: 1}), Inc({Product.stock: 1}))
```

`update()` accepts several operators in one call.

## Update operators

Import them from `beanie.operators`. Each one matches the MongoDB operator of a similar name.

| Group | Operators |
|---|---|
| Fields | `Set`, `Unset`, `Inc`, `Mul`, `Min`, `Max`, `Rename`, `CurrentDate`, `SetOnInsert` |
| Arrays | `Push`, `Pull`, `PullAll`, `AddToSet`, `Pop` |
| Bits | `Bit` |

You can also pass a plain dictionary, such as `{"$set": {"price": 5}}`. Use model fields as keys when you can: `Product.price` instead of `"price"`.

## Arrays: a dict with $ keys

`Push`, `AddToSet` and `Pull` take a value, or a dict. A dict with a key that starts with `$` is read by MongoDB as its update grammar, as in Beanie 2.x. A dict without such a key is one plain value. The examples use the `Product` of this page with one more field, `scores: list[int] = []`.

```python
from beanie.operators import AddToSet, Pull, Push

# $each adds every element of the list, one by one
await product.update(Push({Product.tags: {"$each": ["b", "c"]}}))

# $position and $slice go with $each: put the new elements first and keep two
await product.update(
    Push({Product.tags: {"$each": ["x", "y"], "$position": 0, "$slice": 2}})
)

# only the elements that are not in the array yet are added
await product.update(AddToSet({Product.tags: {"$each": ["a", "b"]}}))

# a condition: remove every score above 4
await product.update(Pull({Product.scores: {"$gt": 4}}))

# a plain value: remove the elements that are equal to it
await product.update(Pull({Product.tags: "a"}))
```

A dict that has no `$` key, such as `{"text": "y"}`, is added or removed as one value (an element of a list of dicts). Beanie does not check the keys of the dict: they go to MongoDB as written. So a dict that comes from a user can carry `$` keys: check it before you put it in an operator. An explicit form for the grammar (`Each(...)`) may come later; the dict form stays.

## Change many documents

Call `update()` on a find query. It changes every document that matches and returns a `WriterResult` (`matched_count`, `modified_count`, `upserted_id`, and `raw`, the pymongo `UpdateResult`).

```python
result = await Product.find(Product.stock > 0).update(
    Set({Product.price: 0.5})
)
print(result.modified_count)
```

One command of the driver changes each document as a whole, but the call is not one atomic step for all of them: a failure in the middle keeps what was already written, and a criterion on a field of a linked document, or `sort`, `skip` and `limit`, make it two steps. See [atomic and non-atomic operations](atomicity.md#every-call-in-one-table) and [update and delete through a link](multi-doc-atomicity.md#update-and-delete-through-a-link).

A query has `set()`, `inc()` and `current_date()` too. They are the method forms of the operators `Set`, `Inc` and `CurrentDate` and take the same options: `Product.find(Product.stock > 0).inc({Product.stock: 1})`. `update_many()` is another name for `update()` on a `find()` query, and `update_one()` is the name on a `find_one()` query.

The update of a query has the scope of `find()`: a soft deleted document is not changed unless the query has `with_deleted=True`, and a class of an inheritance family changes only its own documents unless the query has `with_children=True`.

To change all documents of a class, use `update_all()`:

```python
await Product.update_all(Inc({Product.stock: 100}))
```

## Change one document

`find_one()` queries also have `update()`. It changes the first match only.

```python
await Product.find_one(Product.name == "Tony's").update(
    Inc({Product.stock: 1})
)
```

By default you get the `WriterResult`. To get the document instead, pass `response_type`:

```python
from beanie.queries import UpdateResponse

product = await Product.find_one(Product.name == "Tony's").update(
    Inc({Product.stock: 1}),
    response_type=UpdateResponse.NEW_DOCUMENT,
)
```

| `response_type` | You get |
|---|---|
| `UPDATE_RESULT` | A `WriterResult` (`raw` is the pymongo result). This is the default. |
| `NEW_DOCUMENT` | The document after the change. |
| `OLD_DOCUMENT` | The document before the change. |

## Several operators in one update

You can pass several operators, and several of the same kind. Those of the same kind are merged field by field. If two of them set the same field, the last one wins.

```python
await product.update(Set({Product.price: 1}), Set({Product.stock: 5}))
# one update: {"$set": {"price": 1, "stock": 5}}
```

Calling `update()` again on a query adds to it: the operators are merged, and a driver argument of a later call (`comment`, `hint`, `array_filters`) wins over the same name of an earlier call, so a later `array_filters` replaces the earlier list: give all the filters in one call. A filter that only a later call gives still counts for the names of an earlier call. A step never changes the query it was called on: it returns a new query.

## Elements of a list: matched(), each(), where()

The three positional operators of MongoDB are functions of `beanie.fields`, like `ref()`. They take the list field of a class and give a reference to the element, so the field after them is checked against the model:

```python title="positional_updates.py" hl_lines="3-5"
from beanie.fields import each, matched, where

matched(Basket.lines).qty        # (1)!
each(Basket.lines).qty           # (2)!
where(Basket.lines, "c").qty     # (3)!

await Basket.find_one(Basket.lines.qty == 2).update(
    Set({matched(Basket.lines).qty: 20})
)
await Basket.find_one().update(
    Set({where(Basket.lines, "c").qty: 0}),
    array_filters=[{"c.qty": {"$gt": 4}}],
)
```

1. Compiles to `"lines.$.qty"` (the first array element that matched the query filter).
2. Compiles to `"lines.$[].qty"` (every element of the array).
3. Compiles to `"lines.$[c].qty"` (elements matched by the `"c"` entry in `array_filters`).

No name of a field is taken: a model with a field called `where` or `each` still works as `Basket.lines[0].where`. A name for `where()` starts with a small letter and has only letters and digits. An update that uses `where(..., "c")` without an array filter for `c` is refused when awaited, before a request goes out, with a hint.

## Replace the first match

`find_one(...).replace_one(document)` writes a whole new document over the first match and keeps its `_id`. Nothing matches: `DocumentNotFoundError`, unless you pass `upsert=True`, then the document is inserted.

```python
await Product.find_one(Product.name == "Tony's").replace_one(
    Product(name="Tony's", price=7), upsert=True
)
```

The call builds a `ReplaceOne` query (public in `beanie.queries`) and sends nothing; `await` runs it and gives a `WriterResult` (`None` when the write was queued on a `bulk_writer`). A wrong replacement type, a refused query option, or `bulk_writer` on a two-step selection raises `QueryError` at the `replace_one()` call; unknown driver arguments raise `QueryError` at the `await`.

It takes the driver arguments of a write: `upsert`, `collation`, `hint`, and without a `bulk_writer` also `bypass_document_validation`, `let` and `comment` (the driver does not take those three for a queued write). The `collation` and the `hint` of the query are used too; the argument of the call wins. Any other name the driver does not know is a `QueryError` with a hint and the driver error as its cause. An option of the query that has no sense for a write (`max_time_ms`, `projection_model`, `ignore_cache`, a cursor option such as `batch_size`) is a `QueryError` with a hint, as for `update()` and `delete()` (except as the option of the read step of a write that runs in two steps: a `sort`, `skip`, `limit` or a criterion on a link). On a model with `use_revision`, `replace_one()` writes a new revision and sets it on the replacement object.

## Insert if nothing matches

`upsert()` changes the matching documents. If nothing matches, it inserts the document you give as `on_insert`.

```python
await Product.find(Product.name == "Milka").upsert(
    Set({Product.price: 3}),
    on_insert=Product(name="Milka", price=3),
)
```

`on_insert` is required and must be an instance of the model of the query. `None`, a dictionary or a document of another model raises `UpdateError` when you call `upsert()`, before any request is sent. The awaited call always gives a `WriterResult` (with `upserted_id` set to the inserted document's `id` and `upserted_count=1` when nothing matched and `on_insert` was inserted; you already hold the `on_insert` object).

### Limits of upsert

`upsert()` is two steps, not one MongoDB operation: first the update, and if it matched nothing, a separate insert. Another program can insert the same document between the two steps. What happens then depends on your indexes.

**With a unique index on the key, the race is handled.** The insert fails with a duplicate key, and Beanie runs the update again on the document the other call just inserted. You get no error and no duplicate.

```python
from typing import Annotated
class Stock(Document):
    sku: Annotated[str, Indexed(unique=True)]
    quantity: int = 0

# 20 calls at the same time for a new sku
await asyncio.gather(*[
    Stock.find_one(Stock.sku == "A1").upsert(
        Inc({Stock.quantity: 1}),
        on_insert=Stock(sku="A1", quantity=1),
    )
    for _ in range(20)
])
# one document, quantity == 20
```

The result of such a call is the result of the update, not of the insert. Do not rely on its type to tell whether the document was new.

**Without a unique index, two documents are possible.** Nothing stops the second insert, so two calls at the same time can both insert.

```python
class Product(Document):
    sku: str        # no unique index
    stock: int = 0

await asyncio.gather(
    Product.find_one(Product.sku == "A1").upsert(
        Inc({Product.stock: 1}), on_insert=Product(sku="A1", stock=1)
    ),
    Product.find_one(Product.sku == "A1").upsert(
        Inc({Product.stock: 1}), on_insert=Product(sku="A1", stock=1)
    ),
)
# can leave two documents with sku "A1"
```

Put a unique index on the field you search by.

**A duplicate on another unique field is still an error.** If the insert breaks a different unique index, the update finds nothing to change and `DuplicateKeyError` is raised.

```python
from typing import Annotated
class User(Document):
    name: str
    email: Annotated[str, Indexed(unique=True)]

await User(name="Ann", email="a@example.com").insert()

await User.find_one(User.name == "Bob").upsert(
    Set({User.name: "Bob"}),
    on_insert=User(name="Bob", email="a@example.com"),   # DuplicateKeyError
)
```

**Inside a transaction there is no retry.** A duplicate key error aborts the transaction, so the update cannot be run again in it. The error is raised, and you repeat the whole transaction.

## Actions and update(): side effects only

`update()`, `set()`, `inc()` and `current_date()` on a document are plain commands, like `update()` of a query. **Exactly what you pass is written, nothing else.** The `Update` actions do run, before and after the write, but they are for side effects: starting an external process, a log line, a message, a counter somewhere else. An `Update` action is not meant to change the values of the object. **What an action changes in the object is not written to the database**, so do not use it to set a field; put that in the update you pass, or use a `Save` action with `save()`.

```python
class Product(Document):
    price: float
    updated_by: str = ""

    @before_event(Update)
    def stamp(self):
        self.updated_by = "hook"      # changes the object in memory only


await product.update({"$set": {Product.price: 3.0}})
# the row now has price 3.0 and no updated_by
```

After the call the object in memory is refreshed from the result of the command, so it holds what the database holds, not the change of the action. A call that is queued on a `bulk_writer` does not refresh the object, also not at `commit()`: it keeps the values it had, so reload it with `Model.get(id)` when you need the stored ones.

If the write fails, nothing is refreshed and nothing is restored: after a failed write the object keeps the changes of actions and your own edits, so reload it with `Model.get(id)` or call `rollback()` if state management is on, and do not `save()` it. [The same holds for every write.](atomicity.md#the-object-after-a-failed-write)

Because of that refresh, `update()` of a model with `use_state_management` refuses an object that has unsaved changes: it raises `UsageError` ("the document has unsaved changes, update() would lose them", hint: call `save_changes()` first). Without the refusal the edit would be lost without a word. A clean object and a model without state management are not affected. The same holds for an update queued on a `BulkWriter`: the writer captures the saved state from the object when the call is queued, so an unsaved edit already on the object would be lost from the state. Do not run `update()` on one object in several tasks at once when a before-Update action edits the object: the action's edit makes the object look changed to the next call, which is refused.

Which actions run for which call:

| Call | Actions that run | What the action changes in the object |
|---|---|---|
| `update()`, `set()`, `inc()`, `current_date()` on a document | `Update` (before and after) | not written |
| `save()` | `ValidateOnSave`, `Save` | written (the whole document goes into the write after the actions) |
| `save_changes()` | `ValidateOnSave`, `SaveChanges` | written (the changes are computed after the actions) |
| `replace()` | `ValidateOnSave`, `Replace` | written |
| `insert()` | `ValidateOnSave`, `Insert` | written |
| `update()`, `delete()` of a query, `update_all()` | none | nothing is read from the object |

A query update runs no action, but a model with `use_revision` still gets a new revision on every row it changes (see [Revision](revision.md)).

`save()` and `save_changes()` do not run the `Update` actions. If you need a time stamp or another field that is always written, put the action on `Save` and `SaveChanges` (and `Insert`, `Replace`), not on `Update`.

### Why update() exists

`save()` and `save_changes()` write values that the object holds. They cannot say "add one to whatever is stored now" or "add to the array if it is not there yet". `update()` sends such an operation to the server, and the server does it as one atomic step: `$inc`, `$push`, `$addToSet`, `$pull`, `$min`, `$max`.

Two programs that count with `save()` lose counts: both read `n = 5`, both write `6`. Two programs that count with `update()` do not:

```python
# read and write back: two processes can both write 6
counter = await Counter.get(counter_id)
counter.n += 1
await counter.save()

# one atomic step on the server: two processes always give 7
await counter.inc({Counter.n: 1})
await counter.update({"$inc": {"n": 1}})        # the same
await counter.update({"$addToSet": {"tags": "new"}})
```

An aggregation pipeline (a list of stages) is accepted too:

```python
await counter.update([{"$set": {"n": {"$add": ["$n", 1]}}}])
```

An update operator whose body is not a mapping (`{"$set": 5}`) is an `UpdateError`.

### What an action cannot see

The action cannot see the arguments of the `update()` that runs it, it sees the document. The document of a model with `use_state_management` has no unsaved changes when the first `Update` action runs, because `update()`, `set()` and `inc()` refuse one that has them (see above), so `beanie_state.changes()` is empty in an `Update` action and says nothing about the update. If an action must know what is written, do it where you build the update. To skip an action for one call, name it: `skip_actions=["name_of_the_action"]`.

### No `on_conflict` in 3.0 (migrating from 2.x)

In Beanie 2.x, an `Update` action could modify fields on `self` and Beanie merged those changes into the update command. When the action and `update()` touched the same field, `on_conflict` (`ActionConflictResolution` / `OnConflict`: `UPDATE_WINS`, `ACTION_WINS`, or `RAISE`) and `Settings.action_conflict_resolution` (`Settings.on_conflict`) decided who won, raising `UpdateConflictError` under `RAISE`.

In Beanie 3.0, `update()`, `set()`, and `inc()` write only what you pass, so nothing from an `Update` action is merged and nothing can clash. `on_conflict`, `OnConflict`, `ActionConflictResolution`, `Settings.on_conflict`, `Settings.action_conflict_resolution`, and `UpdateConflictError` are removed. Passing `on_conflict=` to `update()`, `set()`, or `inc()` raises `UsageError`:

```text
UsageError: on_conflict is not an option of update(), set() or inc() any more: what an Update action changes in the object is not written, only what you pass, so nothing can clash.
Hint: Remove on_conflict from the call.
```

To migrate from 2.x, move the field change into the `update()` call itself, or into a `Save` / `SaveChanges` action if you write with `save()` or `save_changes()`:

```python
# 2.x: Update hook modified self and Beanie merged it into update()
# class Product(Document):
#     price: float
#     updated_by: str = ""
#     class Settings:
#         action_conflict_resolution = ActionConflictResolution.UPDATE_WINS
#     @before_event(Update)
#     def stamp(self):
#         self.updated_by = "hook"

# 3.0: pass the field in update(), or stamp it in Save / SaveChanges hooks
from beanie import Document
from beanie.actions import Save, SaveChanges, before_event
from beanie.operators import Set


class Product(Document):
    price: float
    updated_by: str = ""

    @before_event(Save, SaveChanges)
    def stamp_on_save(self):
        self.updated_by = "save-hook"


await product.update(
    Set({Product.price: 3.0, Product.updated_by: "caller"})
)
```

See [Migrating from 2.x](../project/migrating-from-2x.md#actionconflictresolution-and-settingsaction_conflict_resolution) for the full 2.x removal entry.

## Options

| Argument | Meaning | Where |
|---|---|---|
| `session` | A pymongo session, to run the update in a transaction. | all update methods |
| `bulk_writer` | Queue the update in a [BulkWriter](insert.md#many-writes-in-one-request). | `save()`, `replace()`, `replace_many()`, `save_changes()`, `set()`, `inc()`, `current_date()`, `update()` and the query methods |
| `ignore_revision` | Skip the revision check, see [Revision](revision.md). | `save()`, `replace()`, `replace_many()`, `save_changes()`, `update()` on a document |
| `link_rule` | `WriteRules.DO_NOTHING` (default) or `WriteRules.WRITE` to cascade writes to linked documents. See [Relations](relations.md). | `save()`, `replace()`, `replace_many()` |
| `with_deleted` | Allow updating a soft-deleted document (or include soft-deleted documents in `update_all()`). See [Soft delete](soft-delete.md). | all document update/save/replace methods and `update_all()` |
| `with_children` | Include child classes of an inheritance family. See [Inheritance](inheritance.md). | `update_all()` |
| `skip_actions` | Skip some [actions](actions.md) for this call. Not together with `skip_actions_on`. | `save()`, `replace()`, `set()`, `inc()`, `current_date()`, `update()`, `save_changes()`, `replace_many()` |
| `skip_actions_on` | `SkipActionsOn.OWNER` skips all actions of the document, `SkipActionsOn.OWNER_AND_LINKS` also those of the linked documents. Not together with `skip_actions`. | `save()`, `replace()`, `set()`, `inc()`, `current_date()`, `update()`, `save_changes()`, `replace_many()` |
| `on_hook_error` | Handler called if an action raises an error. See [Actions](actions.md). | all document write methods |
| `upsert`, `array_filters`, `collation`, `hint` | Passed to pymongo. Taken also by an update queued on a `bulk_writer`. | `update()` and the query methods |
| `bypass_document_validation`, `let`, `comment` | Passed to pymongo. The driver does not take them for an update queued on a `bulk_writer`: that is a `QueryError`. `update()`, `set()` and `inc()` of one document do not take `bypass_document_validation`: the server refuses it (code 40415, a `QueryError`). | `save()` and `replace()` (all three), `update()`, `set()`, `inc()` and `current_date()` (`let`, `comment`) and the query methods |
| `sort` | Passed to pymongo. A plain `update_one` takes it only on a server that supports it; with `response_type` the update is `find_one_and_update`, which takes it on every server. On a `bulk_writer` it must be a mapping (`{"age": 1}`), not a list of pairs. | `find_one(...).update()` |
| `projection` | The fields of the document that comes back with `response_type` (`find_one_and_update`). Not with a `bulk_writer`: a queued update gives nothing back. | `find_one(...).update()` |

A name the server refuses (for example an unknown keyword to `update()`, `set()` or `inc()` of a document) is refused only after the server was asked, so the `Update` before action of that call has run by then; `save()` refuses a name its replace does not take before any action runs. Any other keyword is handed to the driver as it is; a name the driver does not know is a `QueryError` with a hint and the driver error as its cause, when the update runs (see [Driver arguments have free names](query-options.md#driver-arguments-have-free-names)). Refused with an `UpdateError` and a hint, raised at the call of `update()`, not when the query runs: an update with no change, an empty mapping, a key that is not an operator (`{"name": "x"}`: write `{"$set": {"name": "x"}}`), `response_type` on a query of many documents (use `find_one`) and `return_document` (use `response_type`). With a `bulk_writer`, `projection`, `response_type` and a list `sort` are refused too.
