# Revision

Revision protects against lost updates. Imagine two requests that load the same document, change it and save it. Without protection, the second save silently overwrites the first one. With revision, the second save fails.

## Turn it on

Set `use_revision = True` in `Settings`.

```python
from beanie import Document, DocumentConfig


class Account(Document):
    owner: str
    balance: int

    beanie_config = DocumentConfig(use_revision=True)
```

Beanie then keeps a hidden revision on each document. It is a UUID stored in the database; read it with `document.beanie_state.revision_id` (the name `revision_id` itself is free for your own field). Every save of the document changes it. The row stores it under `_revision_id`; `init_beanie(v2_compatibility=True)` stores it under the 2.x name `revision_id`, and `Settings.revision_key = "rev"` names any key you want (a setting beats the flag).

## What happens

```python
account = await Account(owner="Ann", balance=10).insert()

# Two requests load the same account
first = await Account.get(account.id)
second = await Account.get(account.id)

first.balance = 20
await first.save()        # works, the revision changes

second.balance = 30
await second.save()       # raises RevisionConflictError
```

The second copy carries an old revision. Beanie compares it with the one in the database, sees that the document changed in between, and raises `RevisionConflictError` instead of writing.

Handle the error by loading the document again and repeating your change:

```python
from beanie.exceptions import RevisionConflictError

while True:
    account = await Account.get(account_id)
    account.balance += 10
    try:
        await account.save()
        break
    except RevisionConflictError:
        continue
```

## Which methods check the revision

These methods check it, and each one raises `RevisionConflictError` on an old copy:

- `save()`
- `replace()`
- `update()`, `set()` and `inc()` on a document
- `save_changes()` (needs [state management](state-management.md))

When one of these writes finds no row to change, the error says why, in this order, and its text names the model and the id:

| What is in the database | What you get |
|---|---|
| no row with this id | `DocumentNotFoundError` ("is not in the collection"); `save()` inserts the document instead |
| the row is marked as deleted ([soft delete](soft-delete.md)) and you did not pass `with_deleted=True` | `DocumentNotFoundError` with the hint to call `restore()`; a model with a revision gives this, not a revision error |
| a row with another revision | `RevisionConflictError` ("was changed by someone else"); load the document again and repeat the change |

`delete()` does not check the revision (on a soft-delete model, soft `delete()` and `restore()` still write a new revision without checking the current one). A write by query (`find().update()`, `update_many()`, `update_all()`, a pipeline update, an upsert, a soft delete and a `restore()` by query, also through a `BulkWriter`) does not check the revision, but it gives every row it changes a new one:

```python
await Account.find(Account.owner == "Ann").update({"$set": {"balance": 7}})
```

A copy of the document that you loaded before such an update is stale: its `save()` raises `RevisionConflictError`. The rows of one write get the same new revision. An update that writes the revision key itself (`_revision_id` by default) (`$set`, `$unset`, a pipeline stage) is refused with an `UpdateError`: the key is Beanie's. Two writes leave the revision alone: an `aggregate` with `$out` or `$merge`, and the write of a vector by the embedding worker (it is derived data, and a revision change would make a concurrent `save()` fail for no reason). An update with no change at all (`update({})`) is refused by Beanie with an `UpdateError` before it reaches the driver.

The admin panel and the MCP tools write the same way: a change, a soft delete and an insert that they make in the collection of a model with `use_revision` write a new revision (an insert writes the first one), and the cache of the model is reset. They run no hook and no validation of the model (a write by filter and operators). A collection without a model cannot be written by them: it is refused.

A stale `replace()` or `save()` with a [`BulkWriter`](insert.md#a-stale-revision-on-a-writer): the write is queued and the check runs at `commit()`: `commit()` raises `RevisionConflictError` (the queue before it stays applied, a transaction rolls back). The same holds for a linked document in a cascade.

## Skip the check

To write even though the document changed, pass `ignore_revision=True`:

```python
await second.save(ignore_revision=True)
await second.update({"$set": {"balance": 3}}, ignore_revision=True)
```

This overwrites the other change.

`ignore_revision=True` skips only the check. The write still gives the row a new revision and the object gets it, so a third copy that you loaded earlier cannot save over the replaced row by mistake.

## Replacing the first match

`find_one(...).replace_one(document)` takes a document of the model of the query (anything else is a `QueryError` with a hint) and, on a model with a revision, writes a new revision into the row and sets it on the object you passed. It does not check the old revision: the query you give is the check. A write that failed leaves the revision of the object as it was; a write queued on a `bulk_writer` sets it when the database has applied it.
