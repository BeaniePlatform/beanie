# Inserting

The examples use this model:

```python
from typing import Annotated
from beanie import Document
from beanie.fields import Indexed


class Product(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: float
```

## Insert one document

Call `insert()` on the document. It writes the document to the database and fills in its `id`. It returns the same document. `insert()` does not reload the document from MongoDB, so field values in memory are left unchanged; see [In-memory values after a write](defining-a-document.md#in-memory-values-after-a-write).

```python
product = Product(name="Tony's", price=5.95)
await product.insert()
print(product.id)
```

`create()` does the same. `Product.insert_one(product)` is the class method form and also returns the document.

If the write breaks a unique index, pymongo raises `DuplicateKeyError`. Nothing is written.

## Insert many documents

`insert_many()` takes a list and sends all documents in one request. It returns a `WriterResult`: `inserted_ids` (in the order of the list), `inserted_count` and `raw`, the pymongo `InsertManyResult`.

```python
products = [Product(name=f"Item {i}", price=i) for i in range(3)]
result = await Product.insert_many(products)
print(result.inserted_ids)
```

The documents in your list get their `id` set before anything is written, in the order of the list, as `insert()` gives one. `result.inserted_ids` holds the same ids. If the write fails, a document keeps the `id` it was given, and the database may not have that row: read the result or the error before you use the `id` of a document after a failed call. After an error do not rely on the `id` of the objects: look at the result in the error. The `id` is left on the objects on purpose, so that you can try the write again with the same documents.

`insert_many()` works like `insert()` for every document: the [actions](actions.md) run, once per document. The `before_event` actions of all documents run first, before anything is written, so an error in an action sends nothing. The `after_event` actions run when the write is done. A class that has no insert actions pays nothing for them.

### What `insert_many()` refuses

`insert_many()` checks the list before it writes. Nothing is written when a check fails, and the error is a `QueryError`.

An empty list, or an empty iterator, is an error. An empty list usually means a bug in the code that built it, so Beanie does not answer with an empty result:

```python
await Product.insert_many([])
# QueryError: insert_many needs at least one document
```

Every element must be an instance of the class you call it on that is written into the collection of that class: the class itself, or a subclass of a family with `is_root = True` (see [Inheritance](inheritance.md)). The error names the place of the first wrong element (counted from 0) and its type. A document of a parent class is refused, because it does not belong in the collection of the subclass. An instance of a subclass that has a collection of its own (no `is_root`) is refused too, and the hint names the subclass and the call to use on it:

```python
class Special(Product):
    ...

await Special.insert_many([Special(name="a"), Product(name="b")])
# QueryError: element 1 of the documents is Product, expected Special

await Product.insert_many([Product(name="a"), {"name": "b"}])
# QueryError: element 1 of the documents is dict, expected Product
```

```python
await Product.insert_many([Special(name="a")])
# QueryError: element 0 of the documents is Special, expected Product
# hint: ... Special has a collection of its own: call Special.insert_many(...) on it ...
```

The refusal is the same for `Product.insert_one(Special(name="a"))` and `Product.replace_many([...])`. When `Product` has `is_root = True`, a `Special` instance goes into the collection of `Product` and all three calls take it. `Special.insert_many([Special(name="a")])` and `Special(name="a").insert()` always work.

### When some rows are refused

If the server refuses some rows (a duplicate key, for example) `insert_many()` raises `BulkWriteError`. The rows it wrote stay in the collection, and on a class with `use_revision` the document of a written row keeps its new revision, which is the one in the database. The documents of the refused rows, and of the rows that an ordered write never sent, get their old revision back. `ordered=False` sends every row, so only the refused ones are put back.

The documents of the rows that were written are saved: with state management on they have their baseline (`beanie_state.saved_state`), so `save_changes()` and `rollback()` work on them. The documents of the other rows keep their `id`, they are not saved, and a second `insert()` of one of them writes it with the same `id`.

### Linked documents

With `link_rule=WriteRules.WRITE` the loaded linked documents of all documents in the list are written too, as one plan: the linked documents (`Link`) first, then your documents in one request per collection, then the documents that link back (`BackLink`). A linked document that several of your documents link is written once. A linked document that is not stored is inserted and runs its insert actions only; a stored one is left as it is, as `insert()` does (see [Relations](relations.md#what-an-insert-writes)).

```python
ann = Customer(name="Ann")
orders = [Order(number=1, customer=ann), Order(number=2, customer=ann)]
await Order.insert_many(orders, link_rule=WriteRules.WRITE)
# Ann is written once, then the two orders
```

`replace_many(..., link_rule=WriteRules.WRITE)` writes the linked documents too, checks everything before it writes anything, and works on a writer, as `insert_many()` does.

Nothing is atomic without a transaction: if the write of your documents fails, the linked documents that were written before it stay. Pass a `session` with a started transaction to get all or nothing.

### Skip actions

`skip_actions` and `skip_actions_on` work in `insert()`, `create()`, `insert_one()` and `insert_many()`. `create()` takes everything `insert()` takes (`session`, `bulk_writer`, `link_rule`, `skip_actions`, `skip_actions_on`):

| Call | What is skipped |
|---|---|
| `skip_actions=[Before]` | the chosen actions of your document, not of the linked ones |
| `skip_actions_on=SkipActionsOn.OWNER` | all actions of your document; the linked documents run theirs |
| `skip_actions_on=SkipActionsOn.OWNER_AND_LINKS` | all actions of your document and of the linked documents at any depth |
| `skip_actions=[...]` with `skip_actions_on=...` | `QueryError`: use one of the two, never both |

Only `None` means "not given". A name in the list applies where an action with that name exists. A mass import without actions: `Product.insert_many(items, skip_actions_on=SkipActionsOn.OWNER_AND_LINKS)`.

By default the documents are written in order. If one fails, pymongo raises `BulkWriteError`, the documents before it stay in the database and the rest are not written.

## Many writes in one request

`BulkWriter` collects write operations and sends them together when the block ends. It works with insert, update, replace and delete.

```python
from beanie.bulk import BulkWriter

async with BulkWriter() as writer:
    await Product.insert_one(Product(name="A", price=1), bulk_writer=writer)
    await Product.insert_one(Product(name="B", price=2), bulk_writer=writer)
# both documents are written here
```

Nothing is sent before the block ends. If the block raises an error, nothing is sent at all: the queue is dropped and each discarded document's prior lifecycle state (for example `NEW`, `STORED`, or `MARKED`) is restored. Calling `writer.operations.clear()` discards the queued operations and restores each discarded document's prior lifecycle state in the same way.

You can also create a writer bound to a model class with `Product.bulk_writer(...)`, which accepts the same keyword-only options as `BulkWriter(...)`: `session`, `ordered`, `bypass_document_validation` (skip MongoDB server-side schema validation rules for the batch, default `False`), and `comment` (attached to the bulk write command for server-side logging and auditing, default `None`).

```python
async with Product.bulk_writer(
    ordered=False,
    bypass_document_validation=True,
    comment="catalog-import",
) as writer:
    await Product.insert_one(Product(name="A", price=1), bulk_writer=writer)
```

Without `async with`, call `await writer.commit()` yourself. It always returns a `WriterResult` (see below), which is empty when there was nothing to send.

A writer takes operations for any collections of one database. `commit()` means "send the batch". It does not commit a transaction. After a successful `commit()` the queue is empty. A second `commit()` sends nothing and returns an empty `WriterResult`, so a `commit()` inside `async with` and the commit at the end of the block do not write twice.

The session belongs to the writer: `BulkWriter(session=session)`. A call that is queued on a writer does not take a `session`; `NotSupportedError` is raised and nothing is queued. See [Transactions](transactions.md).

`insert_one(..., bulk_writer=writer)` gives the object its `id` when the insert is queued, before anything is written, the same `id` as `insert()` gives. The `before_event` [actions](actions.md) of the object run at that moment too. Its `after_event` actions run at `commit()`, for an insert that the database applied, and they see the `id` then. If the write fails later, the object keeps an `id` that is not in the database.

```python
writer = BulkWriter()
product = Product(name="A", price=1)
await Product.insert_one(product, bulk_writer=writer)
print(product.id)  # set now, the row is not written yet
await writer.commit()
```

A writer remembers the database when it is made, as a query does. A writer made inside a `Database` block (via `Database(db)` or `Product.beanie_model.database("customer_b")` for a named database) commits to that database, also when `commit()` runs after the block has ended:

```python
from beanie.database import Database

async with Database(client.customer_b):
    writer = BulkWriter()
    await Product.insert_one(Product(name="A", price=1), bulk_writer=writer)

await writer.commit()  # the row is in customer_b
```

A writer made outside a block belongs to the default database of `init_beanie()`. A block that an operation runs in does not change that: the operation is queued and goes to the database of the writer.

```python
writer = BulkWriter()  # made outside a block: the default database
async with Database(client.customer_b):
    await Product.insert_one(Product(name="B", price=2), bulk_writer=writer)

await (
    writer.commit()
)  # the row is in the default database, not in customer_b
```

The same holds the other way round: a writer made in a block keeps the database of that block for operations queued outside it or in another block.

A writer made outside a block keeps the database it was made for, also if `init_beanie()` is called again with another database. An operation for a class of another database raises `DatabaseMismatchError`, and it is not queued.

## A stale revision on a writer

A model with `use_revision = True` checks the revision of a document when it is written (see [Revision](revision.md)). Without a writer an old copy raises `RevisionConflictError` at once. With a writer the operation is only queued, so the check happens at `commit()`: the server finds no row with the revision of your copy, and `commit()` raises `RevisionConflictError`. The other change stays in the database, your write is not applied.

```python
from beanie.bulk import BulkWriter
from beanie.exceptions import RevisionConflictError

part = await Part(note="start").insert()
mine = await Part.get(part.id)
theirs = await Part.get(part.id)
theirs.note = "theirs"
await theirs.save()

mine.note = "mine"
writer = BulkWriter()
await mine.replace(bulk_writer=writer)  # queued, nothing is checked yet
try:
    await writer.commit()
except RevisionConflictError:
    ...  # (await Part.get(part.id)).note == "theirs"
```

- The operations of the queue that were applied before the failing one stay applied, as with any other error in a batch. A writer with a transaction (`BulkWriter(session=session)` inside `async with await session.start_transaction()`) rolls everything back.
- The same holds for a linked document in a cascade (`save(bulk_writer=writer, link_rule=WriteRules.WRITE)`): a linked document with a stale revision raises at `commit()`.
- To write over the other change, queue the call with `ignore_revision=True`: `await mine.replace(bulk_writer=writer, ignore_revision=True)`.
- To handle it, load the document again, apply your change to the fresh copy and queue it again, as in the loop on the [Revision](revision.md) page.

Coming from 2.x: a queued `replace` with a stale revision lost the other edit without a word: `commit()` returned the driver result, and its `matched_count` was lower than the number of queued writes (0 if the stale replace was the only one). Code that checked `matched_count` should catch `RevisionConflictError` now ([Migrating from 2.x](../project/migrating-from-2x.md#the-bulk-writer)).

## Linked documents with a writer

`insert()`, `create()`, `insert_one()`, `replace()`, `save()` and `delete()` take `bulk_writer` together with `link_rule` (`WriteRules.WRITE` or `DeleteRules.DELETE_LINKS`). The call makes the whole plan of the cascade, puts all of it into the writer, and writes nothing. `commit()` sends it.

```python
ann = Customer(name="Ann")
order = Order(number=1, customer=ann)

writer = BulkWriter()
await order.save(link_rule=WriteRules.WRITE, bulk_writer=writer)
print(ann.id, order.id)  # both are set now, nothing is written yet
await writer.commit()  # Ann first, then the order
```

What you can rely on:

- The [actions](actions.md) of every document run when the call is made, once per document. An error in a `before_event` action stops the call and nothing is queued. The `after_event` actions and the saved state are done at `commit()`, for each operation that the database applied (see [actions](actions.md#with-a-bulk-writer)).
- Before `commit()` nothing is changed in the database: no linked document and not your document. This holds for `delete()` too: the linked documents are removed at `commit()`, not at the call.
- The order is the order of the plan. A write cascade sends the linked documents (`Link`) first, then your document, then the documents that link back (`BackLink`). A delete cascade sends all linked documents before your document.
- Only loaded links are followed (`fetch_links=True`). A document that is reached twice, or a cycle, is handled once. A linked document that two owners share is queued once for the same action. A different action on the same linked document on one writer is queued too, in the order of the calls (a save, then a delete of the same Tag: both reach the database and the Tag ends deleted), as the same calls without a writer do. Cycles are not promised: two documents that link to each other have no order that fits both links, so write the documents of a cycle with separate `commit()` calls. Example: `A` links to `B` and `B` links to `A`: queue `B`, `commit()`, then queue `A`, `commit()`.
- A new linked document (no `id`) is inserted and gets its `id` when it is queued. A linked document of a class with [soft delete](soft-delete.md) is marked by `delete()` and removed by `delete(hard=True)`.
- `skip_actions` and `skip_actions_on` work as without a writer.
- A call with a writer does not take a `session`, and `insert_many()` does not take a pymongo argument either (for example `comment=`): `NotSupportedError` is raised for both, and nothing is queued. Give the session and the options to the writer: `BulkWriter(session=session, ordered=False)`.

If `commit()` fails in the middle, what the server applied stays, as described below. A write cascade that fails can leave linked documents written without your document. A delete cascade that fails can leave your document alive with a link to a document that is already gone. A transaction avoids both:

```python
async with client.start_session() as session:
    async with await session.start_transaction():
        writer = BulkWriter(session=session)
        await order.save(link_rule=WriteRules.WRITE, bulk_writer=writer)
        await writer.commit()
```

## How the writer orders the operations

The writer sends the operations in the order of your calls, also when they are for several collections.

```python
async with BulkWriter() as writer:
    await Publisher.insert_one(Publisher(name="P"), bulk_writer=writer)
    await Author.insert_one(Author(name="A"), bulk_writer=writer)
    await Book.insert_one(Book(title="B"), bulk_writer=writer)
    await Author.insert_one(Author(name="C"), bulk_writer=writer)
# sent in this order: publisher, author, book, author
```

On MongoDB 8.0 and newer all of it goes in one request, in exactly this order. On 6.0 and 7.0 consecutive operations of one collection go as one batch, and a change of the collection starts a new batch: the example above is four batches, four requests. The order of the effects is the same on all servers.

What can go wrong: on 6.0 and 7.0 a failure between two batches leaves the earlier batches applied. A cycle between two collections (A points to B and B points to A) is a cycle in the data, no order is valid for both links.

## What commit() returns

`commit()` returns one `WriterResult` after a successful send, the same on every server and also for one collection. Every write gives the same type: `insert_many()`, `update()`, `update_all()`, `delete()`, `delete_all()`, `replace_one()` and the `delete()` of a document return a `WriterResult` too, with the names of the pymongo results (`acknowledged`, `inserted_count`, `inserted_ids`, `matched_count`, `modified_count`, `deleted_count`, `upserted_id`). A field that has no sense for the write is `None` (`modified_count` after a delete), and `raw` is the driver result; any other driver attribute is read through `raw`. A write that the server did not acknowledge (`w=0`) has `acknowledged=False` and no counts. A write that a bulk writer queued returns `None`. Import it with `from beanie.bulk import WriterResult`.

| Field | Meaning |
|---|---|
| `inserted_count`, `matched_count`, `modified_count`, `deleted_count`, `upserted_count` | the counts, with the names of the pymongo `BulkWriteResult` |
| `acknowledged` | `False` for an unacknowledged write (the counts are then 0) |
| `upserted_ids` | the id of each upserted row by the place of its operation in the queue |
| `batches` | the pymongo results per batch, in the order of sending (a list, because one collection can be in several batches). Empty when the client bulk write was used |
| `client_result` | the pymongo `ClientBulkWriteResult` (MongoDB 8.0 and newer, when client bulk write is used), else `None` |
| `by_collection` | the counts per collection name |

```python
result = await writer.commit()
print(
    result.inserted_count,
    result.by_collection["products"]["inserted_count"],
)
```

An empty result has all counts 0, `batches` empty, `client_result` `None`, `by_collection` empty and `acknowledged` `True`.

On MongoDB 8.0 and newer, the writer uses the client bulk write (also for one collection), except when write concerns are unacknowledged (`w=0`) or differ across collections in the same writer, in which case it falls back to per-collection batches. On 6.0 and 7.0 it always uses one request per batch.

The error of a failed `commit()` says where the failed operation is: the `index` of an entry in `error.details["writeErrors"]` is the place of the operation in the queue of the writer (the order of sending), the same on every server.

## One commit at a time

A writer sends one `commit()` at a time. A second `commit()` on the same writer waits for the first one and then sends what is left, usually nothing, and returns an empty `WriterResult`. Two writers do not wait for each other.

```python
first, second = await asyncio.gather(writer.commit(), writer.commit())
# the operations were sent once; second is an empty WriterResult
```

## How to avoid problems

- Use a transaction when you need all or nothing.
- When the order matters, write the documents that others point to first, in a separate `commit()`.
- Keep cycles between collections out of one `commit()`.
- Repeat only what is safe (see below).
- Read the text of the error.

## When commit fails in the middle

`commit()` sends the batch. Without a transaction the server does not undo what it already applied. What can fail: a duplicate key, a write conflict, a lost connection, a timeout, a validation error of the server.

After a failure the writer drops what the server applied and keeps the rest:

| Writer | What is applied | What stays in the queue |
|---|---|---|
| ordered | the operations before the failed one | the failed one and the ones after it |
| unordered | everything that could be applied, on every server | the failed operations |
| inside a transaction | nothing (it is rolled back) | everything |

Operations that were applied are dropped from the queue. The error is the wrapped `BulkWriteError` of the driver on every server, and its text names the collections that were applied, partly applied and not applied. When the client bulk write of MongoDB 8.0 was used, the error of the driver (`ClientBulkWriteException`) is the cause of the cause (`error.__cause__.__cause__`), and its `partial_result` has the driver result for what was applied.

To see what is left, read `writer.operations` (the text of the error lists the collections). A second `commit()` sends only what is left, so after a reported failure it is safe to repeat. To start again, call `writer.operations.clear()` (which empties the queue and restores each discarded document's prior lifecycle state) or make a new writer. There is no method to take out one failed operation: clear the queue and queue again what should still be sent. There is no rollback of what was applied: only a transaction gives that. An operation with an unknown result is different: after a lost connection or a timeout the server may have applied it. Read first, or write it so that it can be repeated.

Three inserts, the second one has a name that is in the collection already (`name` is unique):

| | Ordered, no transaction | Unordered, no transaction | In a transaction |
|---|---|---|---|
| first insert | written | written | rolled back |
| second insert | fails | fails | fails |
| third insert | not sent | written | rolled back |
| left in the writer | second and third | second | all three |

```python
await Product(name="B", price=0).insert()

writer = BulkWriter()  # BulkWriter(ordered=False) for the unordered column
for name in ("A", "B", "C"):
    await Product.insert_one(
        Product(name=name, price=1), bulk_writer=writer
    )
try:
    await writer.commit()
except BulkWriteError as error:
    print(
        error
    )  # names the collections applied, partly applied, not applied
# ordered: "A" is written, the writer holds "B" and "C"
```

Only a transaction gives all or nothing. It needs a replica set or a cluster. A standalone server has no transactions.

```python
async with client.start_session() as session:
    async with await session.start_transaction():
        writer = BulkWriter(session=session)
        await Product.insert_one(
            Product(name="A", price=1), bulk_writer=writer
        )
        await writer.commit()
```

## What `insert_many()` and a writer skip

These two ways are made for speed, so they do less than `insert()` for each document.

| Step | `insert()` | `insert_many()` | `insert_one(..., bulk_writer=...)` |
|---|---|---|---|
| New revision when `use_revision` is on | yes | yes | yes |
| Embedding of text into vectors (`auto_embed`) | yes | yes | yes |
| [Actions](actions.md) (`before_event`, `after_event`) | yes | yes | the `before_event` actions when the insert is queued, the `after_event` actions at `commit()` |
| Validation on save (`validate_on_save`) | yes | yes, for every document before any hook | yes, when the insert is queued |
| `id` set on your object | yes | yes, before the write | yes, when the insert is queued |
| Saved state of [state management](state-management.md) (`is_changed`, `save_changes()`) | yes | yes, for every document written | yes, when `commit()` applied the write |

`insert_many()` validates every document like `insert()` does (when the class has `validate_on_save`), before it runs any hook or writes anything: one bad document stops the call and nothing is written. A validation error of `insert_one(..., bulk_writer=...)` is raised by the call, not by `commit()`.

## Insert or update with save

`save()` inserts a new document, or updates the document if it is already in the database. See [Updating](update.md).

## Options

| Argument | Meaning | Where |
|---|---|---|
| `session` | A pymongo session, to run the insert in a transaction. | `insert()`, `create()`, `insert_one()`, `insert_many()` |
| `link_rule` | Whether to write linked documents too. See [Relations](relations.md). | `insert()`, `create()`, `insert_one()`, `insert_many()` |
| `skip_actions` | Skip some [actions](actions.md) for this call. | `insert()`, `create()`, `insert_one()`, `insert_many()` |
| `skip_actions_on` | `SkipActionsOn.OWNER` skips all actions of the document, `SkipActionsOn.OWNER_AND_LINKS` also those of the linked documents. See above. | `insert()`, `create()`, `insert_one()`, `insert_many()` |
| `on_hook_error` | Handler called if an action raises an error. See [Actions](actions.md). | `insert()`, `create()`, `insert_one()`, `insert_many()` |
| `bulk_writer` | Add the insert to a `BulkWriter` instead of running it now. `insert()`, `create()`, and `insert_one()` still return the document (`self`); `insert_many()` returns `None`. With `insert_many()` no `session` and no pymongo keyword can go with it (`NotSupportedError`), the writer has its own options. | `insert()`, `create()`, `insert_one()`, `insert_many()` |

`insert_many()` forwards extra keyword arguments (such as `ordered`, `bypass_document_validation`, and `comment`) to PyMongo's `insert_many()` and wraps unknown or refused driver arguments in `QueryError` when the driver call runs. See [Options of a query](query-options.md).
