# Non-atomic & multi-document operations

This page covers operations that touch more than one document or run in more than one step: multi-document writes, link criteria, link cascades, `BulkWriter`, migrations, and pairing them with transactions. For single-document guarantees, `inc`/`set`/`update`, optimistic concurrency (`use_revision`), and the full call summary table, see [Atomic operations](atomicity.md).

The results shown here were measured on MongoDB 6.0, 7.0 and 8.0 and were the same on all three. The code blocks are run as tests using this model:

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

## Many documents: a failure keeps what was written

`insert_many()` sends the documents in order. The first one that fails stops the request, and the ones before it are in the database:

```python
await Item.delete_all()
await Item(code="a").insert()

from pymongo.errors import BulkWriteError

try:
    await Item.insert_many([Item(code="b"), Item(code="a"), Item(code="c")])
except BulkWriteError:
    pass
print(await codes())
```

```text
['a', 'b']
```

`b` was written, `c` was not. With `ordered=False` the server goes on after an error and writes every document that can be written:

```python
await Item.delete_all()
await Item(code="a").insert()

try:
    await Item.insert_many(
        [Item(code="b"), Item(code="a"), Item(code="c")], ordered=False
    )
except BulkWriteError as error:
    print(error.details["nInserted"])
print(await codes())
```

```text
2
['a', 'b', 'c']
```

An update of many documents is the same. Here the second document cannot get the code `same`, because the first one has it, so the update stops there and the first document stays changed:

```python
from pymongo.errors import DuplicateKeyError

from beanie.operators import Set

await Item.delete_all()
await Item.insert_many([Item(code=f"c{i}") for i in range(1, 6)])

try:
    await Item.find(Item.code != "none").update(Set({Item.code: "same"}))
except DuplicateKeyError:
    pass
print(await codes())
```

```text
['c2', 'c3', 'c4', 'c5', 'same']
```

A delete of many documents cannot be shown in a few lines, but it works the same way. We deleted 300 000 documents with one `find(...).delete()` and cut the operation on the server with `killOp` (measured by hand, it is not one of the tests of this page): the call raised an error and part of the documents was gone, part was still there. After a failure, run the same delete again: it deletes what is left.

## Update and delete through a link

A criterion on a field of a linked document, such as `Order.customer.city == "Oslo"`, cannot be sent to MongoDB inside an update or a delete: the filter of a write cannot join another collection, and an update pipeline has no `$lookup`. Beanie therefore runs such a write in two steps:

1. It reads the ids of the documents that match, through the links (the same read as `find(..., fetch_links=True)`).
2. It runs the update or the delete on those ids.

Step 1 always reads the database: it never uses the [query cache](cache.md), whatever `use_cache` says, and it takes only the `_id` of each row, cut on the server at the limit below. A condition on the id of the link itself (`Order.customer.id == oslo.id`) is not a criterion on a linked document: it runs as one update or one delete, atomic, with or without `fetch_links=True`.

The two steps are **not atomic**. Between them another client can add an order for Oslo, move an order to another customer, or change a customer's city. The write then changes the ids it read, not the rows that match at the time of the write. Read the result, or use a transaction when the rows must match at the moment of the write.

```python
from beanie.fields import Link


class Customer(Document):
    city: str


class Order(Document):
    customer: Link[Customer]
    status: str


await init_beanie(
    database=client.shop, document_models=[Item, Customer, Order]
)
oslo = await Customer(city="Oslo").insert()
bergen = await Customer(city="Bergen").insert()
await Order(customer=oslo, status="new").insert()
await Order(customer=bergen, status="new").insert()

await Order.find(Order.customer.city == "Oslo").update(
    {"$set": {"status": "sent"}}
)


async def order_statuses():
    orders = await Order.find_all(fetch_links=True).to_list()
    return sorted((order.customer.city, order.status) for order in orders)


print(await order_statuses())
```

```text
[('Bergen', 'new'), ('Oslo', 'sent')]
```

The read and the write use the same `session`, so inside a transaction both steps are part of it. The write is the normal write in its details: `sort()`, `skip()` and `limit()` of the query select the rows in step one, as they do for an update or a delete without a link (such a write always runs in two steps: the ids of the selected rows, then the write by those ids and the filter you gave); `project()` with another model is refused, as for any write (`QueryError`, code `query_option_refused`); `project()` with the class of the query itself is accepted. `find_one(...).update()`, `.update_one()`, `.upsert()`, `.delete()`, `.delete_one()` and `.replace_one()` with such a criterion work the same way: step one reads the id of the first match, step two writes by that id. Nothing matches: the result says so (`matched_count == 0`, `deleted_count == 0`), as without a link. A soft delete with `with_deleted=True` does not mark a row that is already marked, as without a link.

### The limit of 500 000 ids

A write by a criterion on a linked field sends the ids of the matching documents to MongoDB in one command, for example:

```python
await Order.find(Order.customer.city == "DE").update(
    {"$set": {"status": "sent"}}
)
```

An id takes about 17 bytes in the command, and one MongoDB command (a document) may hold 16 MB. So the number of ids is limited by the setting `max_linked_ids` of the class (`beanie_config = DocumentConfig(max_linked_ids=100_000)`), 500 000 by default. When more documents match, the call raises `QueryError` that names the real number of matching documents and the setting: "too many documents (600000) are selected for the write: more than max_linked_ids (500000) documents do not fit one write ...". Nothing is written. The same limit holds for a write with `sort()`, `skip()` or `limit()`.

What to do: narrow the criterion (for example add a date range), or read the ids yourself and write them in parts, 100 000 at a time:

```python
found = await Order.find(
    Order.customer.city == "Oslo", fetch_links=True
).to_list()
ids = [order.id for order in found]
for i in range(0, len(ids), 100_000):
    await Order.find({"_id": {"$in": ids[i : i + 100_000]}}).update(
        {"$set": {"status": "sent"}}
    )
```

A criterion on the fields of the document itself (`Order.status == "new"`) has no such limit: it is one command with the filter.

A `bulk_writer` cannot run such a write: it queues the write without the read, so the call raises `QueryError` with the hint. Run the write without the `bulk_writer`, or read the ids yourself and queue a write by `_id`.

## Linked documents

A call with `link_rule=WriteRules.WRITE` or `DeleteRules.DELETE_LINKS` changes the owner and the documents it links to. It works in two steps. First it makes a **plan**: it walks the links, runs the `before` actions of every document in the plan, and lists the writes. The plan of an insert also reads which linked documents are stored: those are left out, with everything below them (see [What an insert writes](relations.md#what-an-insert-writes)). Then it **applies** the list: for an insert or an update, the linked documents first and the owner last (a back link is written after the owner, so that it can point to the owner's new id). A delete cascade removes every document of the plan: the linked documents are deleted first and the owner last, and the `before` and `after` actions of the owner wrap those of the linked documents, in the order of the list.

The writes of the apply step are separate writes. Each is atomic alone, the call as a whole is not. What a failure leaves depends on where it happens:

| Where it fails | What is left |
|---|---|
| In the plan, for example an action raises an error | nothing: no write was made yet |
| In the apply step, at a linked document | the linked documents that were written before it and the ones written at the same time (all concurrent writes finish before the error is raised); the owner is not written |
| In the apply step, at the owner | all the linked documents; the owner is not written (a delete: the linked documents are gone and the owner is still there, pointing to missing documents) |

A list of links is written at the same time when the call has no session, but the `after` actions of its documents run afterwards, in the order of the list, every time. When one of them fails, the other writes are finished first and then the first error is raised; the errors of the others are notes on it (`error.__notes__`). Nothing keeps running after the call returns. The same holds for `fetch_all_links()` of a document without an id. With a `session` the documents are written one after the other and the first error stops the rest.

Here the owner breaks a unique index. The two windows were written before it:

```python
from beanie.actions import Delete, before_event
from beanie.fields import DeleteRules, Link, WriteRules


class Window(Document):
    x: int

    beanie_config = DocumentConfig(
        indexes=[IndexModel([("x", 1)], unique=True)]
    )

    @before_event(Delete)
    async def guard(self):
        if self.x == 2:
            raise RuntimeError("window 2 must stay")


class House(Document):
    name: str
    windows: list[Link[Window]] = []

    beanie_config = DocumentConfig(
        indexes=[IndexModel([("name", 1)], unique=True)]
    )


await init_beanie(
    database=client.shop,
    document_models=[Item, Window, House],
)
await Window.delete_all()
await House.delete_all()
await House(name="Oak").insert()

house = House(name="Oak", windows=[Window(x=1), Window(x=2)])
try:
    await house.insert(link_rule=WriteRules.WRITE)
except DuplicateKeyError:
    pass
print(sorted(w.x for w in await Window.find_all().to_list()))
print(await House.count())
```

```text
[1, 2]
1
```

When a linked document fails, the owner is not written. The other concurrent writes of the list finish before the call raises the first error, so nothing keeps running after the call returns:

```python
await Window.delete_all()
await House.delete_all()
await Window(x=1).insert()

house = House(name="Elm", windows=[Window(x=10), Window(x=1), Window(x=30)])
try:
    await house.insert(link_rule=WriteRules.WRITE)
except DuplicateKeyError:
    pass
print(sorted(w.x for w in await Window.find_all().to_list()))
print(await House.count())
```

```text
[1, 10, 30]
0
```

An action that raises in the plan stops everything before the first write. This delete would remove three windows and the house, but the action of window 2 raises, so nothing is deleted:

```python
await Window.delete_all()
await House.delete_all()
windows = [await Window(x=i).insert() for i in (1, 2, 3)]
await House(name="Pine", windows=windows).insert()

house = await House.find_one(House.name == "Pine", fetch_links=True)
try:
    await house.delete(link_rule=DeleteRules.DELETE_LINKS)
except RuntimeError as error:
    print(error)
print(await Window.count(), await House.count())
```

```text
window 2 must stay
3 1
```

A soft delete with `DELETE_LINKS` works the same way: the plan first, then the writes.

To make the whole call atomic, run it in a [transaction](#transactions) and pass the `session`; the linked documents join it.

## The bulk writer

A `BulkWriter` queues writes and sends them together:

```python
from beanie.bulk import BulkWriter

await Item.delete_all()
await Item(code="b").insert()

writer = BulkWriter()
for code in ("a", "b", "c"):
    await Item.insert_one(Item(code=code), bulk_writer=writer)
```

Nothing is written yet. The `before` actions of a queued operation run when the operation is queued. Its `after` actions run at `commit()`, for each operation that the database applied (see [actions](actions.md#with-a-bulk-writer)). `commit()` **sends** the queue. It is not the commit of a transaction: without a transaction nothing is rolled back when the sending fails in the middle, and what the server applied stays applied. `async with BulkWriter() as writer:` calls `commit()` when the block ends without an error, and sends nothing when the block raises.

### What a failure leaves

Here the second operation is a duplicate. The writer is ordered, which is the default, so it stops at the first error:

```python
try:
    await writer.commit()
except BulkWriteError as error:
    print([e["index"] for e in error.details["writeErrors"]])
print(await codes(), len(writer.operations))
```

```text
[1]
['a', 'b'] 2
```

`a` was written. `b` failed, `c` was not sent. The queue still holds the failed operation and the one after it: `len(writer.operations)` is 2. The exception is a `BulkWriteError` (the Beanie class that is also the driver class). In `error.details["writeErrors"]` every entry has the `index` of the failed operation: its place in the whole queue of the writer, also when the queue holds several collections. The text of the error names the collections that were applied, partly applied and not applied.

With `ordered=False` the writer does not stop. It applies everything that can be applied, and keeps only the failed operations:

```python
await Item.delete_all()
await Item(code="b").insert()

writer = BulkWriter(ordered=False)
for code in ("a", "b", "c"):
    await Item.insert_one(Item(code=code), bulk_writer=writer)
try:
    await writer.commit()
except BulkWriteError:
    pass
print(await codes(), len(writer.operations))
```

```text
['a', 'b', 'c'] 1
```

### What the error of a failed commit says

Besides its text, the error of a failed `commit()` has four attributes that say what the server applied:

| attribute | what it holds |
|---|---|
| `applied_collections` | the names of the collections whose operations were all applied |
| `partial_collections` | a dictionary, collection name to the number of operations applied, for the collections applied in part |
| `failed_collections` | the names of the collections that had an operation the server refused (empty when the outcome is unknown, for example after a lost connection) |
| `driver_result` | the answer of the driver: on MongoDB 8.0 the partial result of the client bulk write; on 6.0 and 7.0 the list of the results of the batches that went through (the batch that failed is in `error.details`) |

```python
await Item.delete_all()
await Item(code="b").insert()

writer = BulkWriter(ordered=False)
for code in ("a", "b", "c"):
    await Item.insert_one(Item(code=code), bulk_writer=writer)
try:
    await writer.commit()
except BulkWriteError as error:
    print(error.applied_collections, error.partial_collections)
    print(error.failed_collections)
```

```text
[] {'Item': 2}
['Item']
```

An error that is not a driver error (a BSON encoding error, a cancelled task) is raised as it is and has none of the four. When the outcome is unknown, for example after a lost connection, `failed_collections` is empty and `driver_result` is `None` on MongoDB 8.0. In a transaction on 6.0 and 7.0 `driver_result` still lists the batches that were rolled back.

They are the same on both ways of sending. In a transaction nothing is applied, so `applied_collections` is empty and `partial_collections` is `{}`; `failed_collections` still names the collections that had a refused operation.

The error of an unordered writer covers every batch that was sent: `error.details` has the counts (`nInserted`, `nUpserted`, ...) and the `upserted` ids of the batches that went through as well as of the failed ones, and the text ends with the counts ("Rows so far: 2 inserted."). It is the same on MongoDB 6.0, 7.0 and 8.0.

The error of an ordered writer says the same about what was written before it stopped: the counts in `error.details` and in the text ("Rows so far: 3 inserted.") are the rows of the whole commit, the batches of the earlier collections as well as the rows of the batch that failed, on MongoDB 6.0, 7.0 and 8.0 alike. In a transaction nothing is applied: the text of the error names no rows, and `error.details` still holds counts that the server gave before it stopped (they were rolled back and are not kept), so do not read them as stored rows. With the one request of MongoDB 8.0 these are the counts of the whole request; with one request per collection (6.0 and 7.0) they are the counts of the batch that failed only. The write concern errors of the earlier batches are not added to the error of a failed batch: it keeps its own.

In a transaction nothing is applied. The writer takes the session: `BulkWriter(session=session)`. A call that queues an operation does not take a `session` of its own; it raises `NotSupportedError` and tells you to give the session to the writer.

```python
# needs a replica set
await Item.delete_all()
await Item(code="b").insert()

try:
    async with client.start_session() as session:
        async with await session.start_transaction():
            writer = BulkWriter(session=session)
            for code in ("a", "b", "c"):
                await Item.insert_one(Item(code=code), bulk_writer=writer)
            await writer.commit()
except BulkWriteError:
    pass
print(await codes(), len(writer.operations))
```

```text
['b'] 3
```

All three cases, for three inserts where the second is a duplicate:

| | `a` | `b` | `c` | Left in the queue |
|---|---|---|---|---|
| ordered (default) | written | failed | not sent | `b`, `c` |
| `ordered=False` | written | failed | written | `b` |
| in a transaction | rolled back | failed | rolled back | all three |

The results are the same on MongoDB 6.0, 7.0 and 8.0.

### What can fail in the middle

A duplicate key, a write conflict, a lost connection, a timeout, a validation error of the server. A hook that raises while a cascade is planned fails before anything is sent.

### What to do after a failure

- **Look.** `writer.operations` shows what is left. It is a `QueuedOperations` (`beanie.bulk.QueuedOperations`), a live view that reads like a list: `len()` and iteration.
- **Repeat.** A second `commit()` sends only what is left. A failed operation fails again if its cause is still there, for example a duplicate key: fix the document or drop the queue first.
- **Drop.** `writer.operations.clear()` empties the whole queue. Start again with a new writer.
- **Undo.** There is no rollback. The only way to all or nothing is a transaction. Without it, undo what was applied by hand: the error says which collections were applied.

```python
writer = BulkWriter()
await Item.delete_all()
await Item(code="b").insert()
for code in ("a", "b", "c"):
    await Item.insert_one(Item(code=code), bulk_writer=writer)
try:
    await writer.commit()
except BulkWriteError:
    pass

try:
    await writer.commit()
except BulkWriteError:
    print("fails again: b is still a duplicate")
print(len(writer.operations))
writer.operations.clear()
print(len(writer.operations))
```

```text
fails again: b is still a duplicate
2
0
```

### The result

`commit()` always returns a `WriterResult`, also for one collection, and an empty one when there was nothing to send:

```python
await Item.delete_all()
writer = BulkWriter()
for code in "xyz":
    await Item.insert_one(Item(code=code), bulk_writer=writer)

result = await writer.commit()
print(result.inserted_count, len(writer.operations))
empty = await writer.commit()
print(empty.inserted_count)
```

```text
3 0
0
```

| Field | Meaning |
|---|---|
| `inserted_count`, `matched_count`, `modified_count`, `deleted_count`, `upserted_count`, `acknowledged` | the totals, the same on every server |
| `by_collection` | the same counts for each collection |
| `batches` | the driver results of the batches in the order they were sent (MongoDB 6.0 and 7.0); empty on 8.0 |
| `client_result` | the driver result of the client bulk write (MongoDB 8.0 and newer); `None` on 6.0 and 7.0 |

### How the writer sends and in which order

The writer sends the operations in the exact order of the queue (for a cascade: the order of the plan).

- On **MongoDB 8.0** and newer (PyMongo 4.9 or newer) it sends all of it in one request, the client bulk write of the server, also when there is one collection.
- On **MongoDB 6.0 and 7.0** it sends the consecutive operations of one collection as one batch and starts a new batch when the collection changes. Interleaved collections give more requests. A failure between two batches leaves the earlier batches applied.

```python
class Other(Document):
    code: str

    beanie_config = DocumentConfig(
        indexes=[IndexModel([("code", 1)], unique=True)]
    )


await init_beanie(
    database=client.shop,
    document_models=[Item, Window, House, Other],
)
await Item.delete_all()
await Other.delete_all()
await Other(code="dup").insert()

writer = BulkWriter()
await Item.insert_one(Item(code="first"), bulk_writer=writer)
await Other.insert_one(Other(code="dup"), bulk_writer=writer)
await Item.insert_one(Item(code="last"), bulk_writer=writer)
try:
    await writer.commit()
except BulkWriteError:
    pass
print(await codes(), len(writer.operations))
```

```text
['first'] 2
```

The first item was written, the duplicate failed, the last item was not sent. The same result on 6.0, 7.0 and 8.0. To avoid trouble: keep a cycle between collections (A points to B and B points to A) out of one commit, write the documents that others point to in a step of their own when the order matters, and use a transaction when you need all or nothing.

### Two commits at once

A writer sends one commit at a time. A second `commit()` waits for the first one and then sends what is left, usually nothing:

```python
import asyncio

await Item.delete_all()
writer = BulkWriter()
for code in "pqr":
    await Item.insert_one(Item(code=code), bulk_writer=writer)

first, second = await asyncio.gather(writer.commit(), writer.commit())
print(first.inserted_count, second.inserted_count)
```

```text
3 0
```

Two different writers do not wait for each other. The commit at the end of `async with BulkWriter()` is under the same lock, so an explicit `commit()` inside the block is not sent twice.

### A cascade and a writer

`insert_one()`, `replace()`, `save()`, `delete()` (also with `hard=True`) and the soft `delete()` take both `link_rule` and `bulk_writer`. The call builds the plan at once (the `before` actions of every document run once, now) and puts the whole list into the writer: the forward-linked documents first, then the owner, then the back-linked documents (for a delete, all the linked documents before the owner). Both kinds of links are followed. Nothing changes in the database until `commit()`:

```python
await Window.delete_all()
await House.delete_all()

writer = BulkWriter()
house = House(name="Fir", windows=[Window(x=31), Window(x=32)])
await House.insert_one(
    house, link_rule=WriteRules.WRITE, bulk_writer=writer
)
print(await Window.count(), await House.count(), len(writer.operations))

result = await writer.commit()
print(await Window.count(), await House.count(), result.inserted_count)
```

```text
0 0 3
2 1 3
```

A delete works the same way. The linked documents are not deleted at the call, only at `commit()`:

```python
house = await House.find_one(House.name == "Fir", fetch_links=True)
writer = BulkWriter()
await house.delete(link_rule=DeleteRules.DELETE_LINKS, bulk_writer=writer)
print(await Window.count(), await House.count(), len(writer.operations))

await writer.commit()
print(await Window.count(), await House.count())
```

```text
2 1 3
0 0
```

The failure rules of the writer apply to the whole list. Here the owner breaks its unique index at `commit()`. The two windows are before it in the list, so they were written; the owner stays in the queue:

```python
await House(name="Elm").insert()

writer = BulkWriter()
elm = House(name="Elm", windows=[Window(x=33), Window(x=34)])
await House.insert_one(elm, link_rule=WriteRules.WRITE, bulk_writer=writer)
try:
    await writer.commit()
except BulkWriteError:
    pass
print(sorted(w.x for w in await Window.find_all().to_list()))
print(await House.count(), len(writer.operations))
```

```text
[33, 34]
1 1
```

(The first line is the windows, the second the number of houses and the operations left in the queue.) A transaction gives all or nothing here too: `BulkWriter(session=session)`. A `session` on the call next to a `bulk_writer` is refused with `NotSupportedError`.

## Migrations

[Migrations](migrations.md) run each migration in a transaction by default, so a migration that fails leaves nothing. That needs a replica set: on a standalone server the first write fails with `OperationFailure: Transaction numbers are only allowed on a replica set member or mongos`, and you run with `--no-use-transaction`. (see [Transactions](migrations.md#transactions) of the migrations page). The record in `migrations_log` is written in the same transaction as the data. A transaction has limits (60 seconds by default and a size limit), so a big collection may need `--no-use-transaction` and a migration that is safe to run twice.

Without a transaction the work is written in batches (an iterative migration) or in your own calls (a free fall migration), one after the other. We ran an iterative migration with `batch_size=2` over 7 notes whose function raises an error for the fifth one:

| Run | Notes after the failure | `migrations_log` |
|---|---|---|
| default, replica set | all 7 as before | unchanged |
| `--no-use-transaction` | notes 1 to 4 converted, 5 to 7 as before | unchanged |

The migration is not marked as done after a failure, so the next run starts it again from the first document. Without a transaction the data change is committed first and the record after it, so a stop between the two can also make the next run repeat the migration. Write it so that a second run is safe: a document that is already converted must not break it or change it again. The old class of an iterative migration cannot read a document that already has the new shape, so list the new fields as optional there or convert in a way that tolerates both. A free fall migration gets a `session`: use it in every call, so that the work joins the transaction.

## Transactions

A transaction makes the writes in it succeed or fail together. Start it with pymongo and pass the same `session` to every call that belongs to it (see [Transactions](transactions.md) for the list of calls). If the block raises an error, everything in it is rolled back, also the calls that already returned:

```python
# needs a replica set
await Item.delete_all()
await Item(code="keep").insert()

try:
    async with client.start_session() as session:
        async with await session.start_transaction():
            await Item(code="t1").insert(session=session)
            await Item.find(Item.code == "keep").update(
                Set({Item.n: 42}), session=session
            )
            await Item.insert_many(
                [Item(code="t2"), Item(code="t3")], session=session
            )
            raise RuntimeError("stop")
except RuntimeError:
    pass
print(await codes(), (await Item.find_one(Item.code == "keep")).n)
```

```text
['keep'] 0
```

A write with a failing step inside the transaction rolls back the earlier steps too:

```python
# needs a replica set
await Item.delete_all()
await Item(code="d").insert()

try:
    async with client.start_session() as session:
        async with await session.start_transaction():
            await Item(code="e").insert(session=session)
            await Item(code="d").insert(session=session)
except DuplicateKeyError:
    pass
print(await codes())
```

```text
['d']
```

`e` was inserted first, but the transaction was rolled back, so it is gone.

Things to know:

- A call without the `session` is **not** in the transaction. It is written at once and stays written when the transaction aborts.
- A standalone server has no transactions. The first write with a session fails with `OperationFailure: Transaction numbers are only allowed on a replica set member or mongos`, and nothing is written.
- Keep transactions short. A transaction that stays open holds locks and the server aborts it after a time limit (60 seconds by default).
- A read with a session does not use the [query cache](cache.md).
