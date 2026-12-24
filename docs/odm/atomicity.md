# Atomic operations

This page says which Beanie calls are atomic, how single-document updates (`inc`, `set`, `update`) and optimistic concurrency (`use_revision`) work, and when you do not need a transaction. For multi-document writes, link criteria, link cascades, `BulkWriter`, migrations, and transactions, see [Non-atomic & multi-document operations](multi-doc-atomicity.md). The results shown here were measured on MongoDB 6.0, 7.0 and 8.0 and were the same on all three. The code blocks are run as tests.

## What MongoDB guarantees

- A write to **one document** is atomic. All its changes happen together or none of them happens, also the changes inside embedded documents and arrays. A reader sees the document before the write or after it, never half of it.
- **Nothing more.** A call that writes several documents (insert many, update many, delete many) is a series of one-document writes. If it fails in the middle, the documents already written stay written. MongoDB does not roll them back.
- A **transaction** makes several writes atomic together. It needs a replica set or a sharded cluster; a single standalone server has no transactions.

The examples on this page use this model. The unique index on `code` is a way to make a write fail on purpose.

```python
from pymongo import AsyncMongoClient, IndexModel

from beanie import Document, DocumentConfig, init_beanie


class Item(Document):
    code: str
    n: int = 0

    beanie_config = DocumentConfig(
        indexes=[IndexModel([("code", 1)], unique=True)],
        use_state_management=True,
    )


client = AsyncMongoClient("mongodb://localhost:27017")
await init_beanie(database=client.shop, document_models=[Item])


async def codes():
    return sorted(item.code for item in await Item.find_all().to_list())
```

## Every call in one table

| Call | What it sends | Atomic? | A failure in the middle leaves |
|---|---|---|---|
| `insert()` | one insert | yes | nothing |
| `insert_many()` | one request, documents in order | no | the documents before the first error (all the others with `ordered=False`) |
| `insert_many()` with `link_rule=WriteRules.WRITE` | a plan for all documents, the linked documents first, then the owners | no | see [Linked documents](multi-doc-atomicity.md#linked-documents) |
| `replace()` | one replace of one document | yes | the old document |
| `replace_many()` | a read that checks every document, then one request of replaces | no | the checks run before any write (a missing, repeated or soft deleted document, a changed revision): when one fails nothing is written; an error in the write itself leaves the documents replaced before it |
| `save()` | one update with upsert | yes | the old document, or no document |
| `save_changes()` | one update of the changed fields | yes | the old document |
| `update()`, `set()`, `inc()` on a document | one update of one document | yes | the old document |
| `update(..., upsert=True)` on a document | two steps: insert the whole object (unless it is stored), then update | no | a new row with the defaults and without the update, or no row; see [update with upsert=True](#update-with-upserttrue-on-a-document) |
| `find_one(...).update(...)` | one update of one document | yes | the old document |
| `find(...).update(...)`, `update_all()` | one update for many documents | no, each document is | the documents before the failing one are changed |
| `find(...).update(...)`, `find(...).delete()` with `sort`, `skip` or `limit` | a read of the ids with those options (only `_id` is read), then one write by those ids and the filter you gave | no, the read and the write are two steps | a row that stops matching between the steps is not written (the filter is checked again by the write); a row that starts matching, or moves in the sort order, between the steps is missed; the documents written before a failure stay written |
| `find(...).update(...)`, `find(...).delete()` with a criterion on a field of a linked document | a read of the ids through the links, then one write by those ids | no, the read and the write are two steps | the rows that changed between the two steps may be missed or changed by mistake; see [Update and delete through a link](multi-doc-atomicity.md#update-and-delete-through-a-link) |
| `delete()` on a document, `delete(hard=True)` | one delete | yes | the document stays |
| `find(...).delete()`, `delete_all()` | one delete for many documents | no, each document is | the documents deleted before the failure stay deleted |
| `delete()` of a soft delete document | one update that sets `_deleted_at` | yes | the document stays live |
| `find(...).delete()` of a soft delete class | one update for many documents | no, each document is | the documents marked before the failure stay marked |
| any of these with `link_rule` | a plan, then one write for every linked document and one for the owner | no | see [Linked documents](multi-doc-atomicity.md#linked-documents) |
| `BulkWriter.commit()` | the queue, in one request (8.0) or in batches (6.0 and 7.0) | no | see [The bulk writer](multi-doc-atomicity.md#the-bulk-writer) |
| a migration | a transaction by default; batches without one | with a transaction | see [Migrations](multi-doc-atomicity.md#migrations) |
| `init_beanie()` | the indexes, one after another | no | the indexes made before the error |

The sections below cover single-document atomicity, revisions, and repeating failed calls. Multi-document writes, links, `BulkWriter`, migrations, and transactions are on [Non-atomic & multi-document operations](multi-doc-atomicity.md).

## One document: all or nothing

The calls that write one document do not leave a half written document, also when they change several fields. Here the update sets `n` and `code`, and `code` breaks the unique index, so `n` stays as it was:

```python
from pymongo.errors import DuplicateKeyError

from beanie.operators import Set

await Item.delete_all()
await Item(code="a", n=1).insert()
await Item(code="b", n=1).insert()

first = await Item.find_one(Item.code == "a")
try:
    await first.update(Set({Item.n: 5, Item.code: "b"}))
except DuplicateKeyError:
    pass
print((await Item.find_one(Item.code == "a")).n)
```

```text
1
```

`replace()` and `save_changes()` do the same: the document in the database is the old one or the new one.

```python
first = await Item.find_one(Item.code == "a")
first.n, first.code = 9, "b"
try:
    await first.replace()
except DuplicateKeyError:
    pass
print((await Item.find_one(Item.code == "a")).n)
```

```text
1
```

### The object after a failed write

A failed write leaves the database as the sections above say, and it does not touch the object in memory: nothing is restored, for `insert()`, `save()`, `save_changes()`, `replace()` and `update()` alike. After a failed write the object keeps the changes of actions and your own edits, so reload it with `Model.get(id)` or call `beanie_state.rollback()` if state management is on, and do not `save()` it: that would write the edits you meant to drop. (The one thing that is put back is the revision id of an `insert()`; the other calls set the new revision on the object only after the database applied the write.)

```python
first = await Item.find_one(Item.code == "a")
first.n, first.code = 9, "b"
try:
    await first.save()
except DuplicateKeyError:
    pass
print(first.n, first.code)
first.beanie_state.rollback()
print(first.n, first.code)
```

```text
9 b
1 a
```

A successful `update()` is different: it refreshes the object from the result, so a change of an `Update` action that is not written disappears. A failed one has no result to refresh from.

## Why update() and not save() for a counter

`save()` and `save_changes()` write the values that your object holds. Two programs that read the same row and write it back lose one change. `update()`, `set()` and `inc()` send the operation (`$inc`, `$push`, `$addToSet`), and the server does it as one atomic step on the row, so two programs do not lose each other. A bulk of `update()` calls is not atomic as a whole (see the table), but each call is.

```python
await Item.delete_all()
await Item(code="counter").insert()

# read and write back: both read 0, both write 1, one change is lost
first = await Item.find_one(Item.code == "counter")
second = await Item.find_one(Item.code == "counter")
first.n += 1
second.n += 1
await first.save()
await second.save()
print((await Item.find_one(Item.code == "counter")).n)

# the server adds: both changes count
await Item.find_one(Item.code == "counter").update(Set({Item.n: 0}))
first = await Item.find_one(Item.code == "counter")
second = await Item.find_one(Item.code == "counter")
await first.inc({Item.n: 1})
await second.inc({Item.n: 1})
print((await Item.find_one(Item.code == "counter")).n)
```

```text
1
2
```

## update with upsert=True on a document

`await document.update(..., upsert=True)` on an object that may not be stored yet does two things, one after the other. It is not one MongoDB operation and it is not atomic.

1. **Step one, insert.** If the row with the `_id` of the object is not in the collection, the whole object is inserted: every field with its value or default, and the `_id` (a new one when the object has none). The Insert actions run (`before_event(Insert)` and `after_event(Insert)`). If the row is stored already, step one is skipped and no Insert action runs.
2. **Step two, update.** The update runs on the row, the same as an update without `upsert`. The Update actions run.

```python
await Item.delete_all()
fresh = Item(code="u")  # not stored, n has its default 0
await fresh.update(Set({Item.n: 5}), upsert=True)
row = await Item.find_one(Item.code == "u")
print(row.code, row.n)

stored = await Item.find_one(
    Item.code == "u"
)  # stored: only the update runs
await stored.update(Set({Item.n: 6}), upsert=True)
print((await Item.find_one(Item.code == "u")).n)
```

```text
u 5
6
```

What can happen between the two steps, because another program works on the same collection at the same time:

```text
Your program                      Another program
1. look: no row with this _id
                                  inserts a row with this _id
2. insert: DuplicateKeyError on _id
   -> step one is skipped, no error
3. update: changes the row of the other program (its other fields stay)

Your program                      Another program
1. insert: row is there
                                  deletes the row
2. update: finds no row -> DocumentNotFoundError (the same error as an update without upsert)
```

- **The row is deleted between the steps.** The update finds nothing and raises `DocumentNotFoundError`. The inserted row is gone, nothing is left.
- **Another program inserts the same `_id` first.** The duplicate key on the `_id` of step one is not an error: step one is skipped and the update changes the row that is there. The fields of the other program stay, only the update is applied. A duplicate key on another unique index is raised as `DuplicateKeyDriverError`, which is also a `DuplicateKeyError` (see [Errors](errors.md)).
- **The update fails.** The row of step one stays in the collection, inserted with the defaults and without the update.
- **A `bulk_writer`** cannot run the two steps and raises `UpdateError`. Use `save()` for one upsert in a writer.

`save()` is not this: it is one update with upsert, it runs the Save actions and no Insert action, see the table above. Before Beanie 3 `update(upsert=True)` was one MongoDB upsert that created the row from the update alone, without the defaults of the other fields and without the Insert actions.

## Soft delete and hard delete

A soft delete of one document is one update that sets `_deleted_at`, so it is atomic: the document is live or marked, nothing in between. `delete(hard=True)` is one delete. A soft delete of many documents (`find(...).delete()`, `delete_all()` on a [soft delete](soft-delete.md) class) is one update for many documents, so it follows the rule of the update of many: the documents marked before a failure stay marked.

## init_beanie

`init_beanie` creates the collections and the indexes of the models one after another, in the order of `document_models`. It stops at the first error. The indexes made before the error stay, the ones after it are not made. Here the unique index of `B` cannot be built, because the collection has two equal values:

```python
class A(Document):
    k: str

    beanie_config = DocumentConfig(
        name="a",
        indexes=[IndexModel([("k", 1)], name="a_k")],
    )


class B(Document):
    k: str

    beanie_config = DocumentConfig(
        name="b",
        indexes=[IndexModel([("k", 1)], unique=True, name="b_k")],
    )


class C(Document):
    k: str

    beanie_config = DocumentConfig(
        name="c",
        indexes=[IndexModel([("k", 1)], name="c_k")],
    )


database = client.shop
for name in ("a", "b", "c"):
    await database.drop_collection(name)
await database["b"].insert_many([{"k": "same"}, {"k": "same"}])

try:
    await init_beanie(database=database, document_models=[A, B, C])
except DuplicateKeyError:
    pass


async def index_names():
    return {
        name: sorted(await database[name].index_information())
        for name in ("a", "b", "c")
    }


print(await index_names())
```

```text
{'a': ['_id_', 'a_k'], 'b': ['_id_'], 'c': []}
```

`init_beanie` is safe to run again. A repeated call that fails leaves the setup of an earlier call working, and a class that was never set up stays not set up. Fix the data and run it again, and it makes what is missing:

```python
await database["b"].delete_one({"k": "same"})
await init_beanie(database=database, document_models=[A, B, C])
print(await index_names())
```

```text
{'a': ['_id_', 'a_k'], 'b': ['_id_', 'b_k'], 'c': ['_id_', 'c_k']}
```

## Revision

[Revision](revision.md) (`use_revision = True`) protects one document against a **concurrent edit**: two programs load the same document and both save it. The second save raises `RevisionConflictError` instead of overwriting the first one. These calls check the revision on an old copy:

| Call | Checks the revision |
|---|---|
| `save()`, `replace()`, `update()`, `save_changes()`, `inc()`, `set()` on a document | yes |
| `delete()` on a document | no |
| `find(...).update(...)`, `update_all()` | no, but they give every row they change a new revision, so a stale copy cannot save over them |
| `replace_many()` | yes: a stale copy raises `RevisionConflictError` before anything is written |
| `replace()` with a `bulk_writer` | at `commit()`: a stale copy raises `RevisionConflictError` and is not written ([a stale revision on a writer](insert.md#a-stale-revision-on-a-writer)) |
| `save()` with a `bulk_writer` | at `commit()`: a stale copy raises `RevisionConflictError` and is not written (the operations queued before it stay applied; [a stale revision on a writer](insert.md#a-stale-revision-on-a-writer)) |
| `insert_many()` | no |

What it does not protect:

- A change of several documents. The revision of one document says nothing about another one.
- A delete. `delete()` removes a document that somebody changed after you loaded it.
- A query update. It does not check the revision, so it changes the rows whatever they hold, but it gives them a new revision, so a stale copy cannot save over it:

```python
from beanie.exceptions import RevisionConflictError


class Account(Document):
    owner: str
    balance: int = 0

    beanie_config = DocumentConfig(use_revision=True)


await init_beanie(database=client.shop, document_models=[Item, Account])
await Account.delete_all()
account = await Account(owner="Ann", balance=10).insert()

stale = await Account.get(account.id)
fresh = await Account.get(account.id)
fresh.balance = 20
await fresh.save()

try:
    await stale.save()
except RevisionConflictError:
    print("the stale copy is refused")

loaded = await Account.get(account.id)
await Account.find(Account.owner == "Ann").update(Set({Account.balance: 7}))
try:
    await loaded.save()
except RevisionConflictError:
    print("the copy loaded before the query update is refused")
print((await Account.get(account.id)).balance)
```

```text
the stale copy is refused
the copy loaded before the query update is refused
7
```

The query update gave the row a new revision, so the old copy, with the balance 20, could not overwrite the 7.

`replace_many()` checks the revision of every document before it writes anything, and a stale copy raises the error. A `replace()` or `save()` that goes through a `BulkWriter` raises the same error at `commit()`. The other operations of the writer are still applied. Inside a transaction the error leaves the block like any error, and the transaction rolls back:

```python
from beanie.bulk import BulkWriter

account = await Account(owner="Bob", balance=1).insert()
stale = await Account.get(account.id)
fresh = await Account.get(account.id)
fresh.balance = 2
await fresh.save()

stale.balance = 3
try:
    await Account.replace_many([stale])
except RevisionConflictError:
    print("replace_many refuses the stale copy")

writer = BulkWriter()
await stale.replace(bulk_writer=writer)
try:
    await writer.commit()
except RevisionConflictError:
    print("commit refuses the stale copy")
print((await Account.get(account.id)).balance)
```

```text
replace_many refuses the stale copy
commit refuses the stale copy
2
```

A `save()` through a writer behaves the same way, and so does a `save()` without a writer, which raises at the call:

```python
account = await Account(owner="Cy", balance=1).insert()
stale = await Account.get(account.id)
fresh = await Account.get(account.id)
fresh.balance = 2
await fresh.save()

stale.balance = 3
writer = BulkWriter()
await stale.save(bulk_writer=writer)
try:
    await writer.commit()
except RevisionConflictError:
    print("commit refuses the stale copy")
print((await Account.get(account.id)).balance)
```

```text
commit refuses the stale copy
2
```

## Repeating a call after a failure

After a failure you often do not know how far the call went. A call is safe to repeat when running it twice gives the same state as running it once:

| Call | Safe to repeat? |
|---|---|
| `Set` update, `replace()`, `save()`, `save_changes()` | yes |
| `delete()`, `find(...).delete()` | yes: the second run deletes what is left (the count of deleted documents is 0 when nothing is left) |
| `Inc` update, `Push` to an array | no: every run adds again |
| `insert()` of a document that has no `id` yet | no: a repeat can write a second copy; a unique key on the data turns the repeat into a `DuplicateKeyError` |
| `insert_many()` after a partial write | no: the documents that were written are written again, or raise `DuplicateKeyError` |

```python
from beanie.operators import Inc

await Item.delete_all()
item = await Item(code="idem").insert()

for _ in range(3):
    await Item.find_one(Item.code == "idem").update(Inc({Item.n: 1}))
print((await Item.find_one(Item.code == "idem")).n)

for _ in range(3):
    await Item.find_one(Item.code == "idem").update(Set({Item.n: 10}))
print((await Item.find_one(Item.code == "idem")).n)

first = await item.delete()
second = await item.delete()
print(first.deleted_count, second.deleted_count)
```

```text
3
10
1 0
```

An `id` that you choose makes a repeated `insert()` visible. The second insert of the same `id` raises an error instead of writing a second copy:

```python
from beanie.fields import PydanticObjectId

await Item.delete_all()
chosen = PydanticObjectId()
await Item(id=chosen, code="once").insert()
try:
    await Item(id=chosen, code="once").insert()
except DuplicateKeyError:
    print("the first insert went through")
print(await codes())
```

```text
the first insert went through
['once']
```

MongoDB drivers retry a write of one document and `insert_many()` once after a network error (retryable writes, on by default in pymongo). An update or a delete of many documents is not retried. This is a rule of MongoDB and the driver, it is not measured here.

## What to do

- Need several documents to change together: use a transaction, on a replica set.
- No transaction available: write in an order where every step leaves a state the program can understand, and make every step safe to repeat. Write the linked documents first and the owner last, or the other way round, but the same way every time.
- Put a unique index on what must stay unique, and give the document an `id` that you choose when a repeated `insert()` must be detected: the repeat then raises `DuplicateKeyError` and you know the first one went through.
- Prefer `Set` to `Inc` when a call may run twice, or keep a marker on the document that says the step was done.
- Use `use_revision` for the lost update of one document, and a transaction for anything that spans documents.
- After a failed write of many documents, read the data before you repeat the call: part of it is written.
