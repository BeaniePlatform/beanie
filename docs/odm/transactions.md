# Transactions

A transaction makes several writes succeed or fail together. MongoDB runs transactions only on a replica set or a sharded cluster, not on a single standalone server.

In Beanie you start the transaction with pymongo and pass the same `session` to every call that must be part of it.

```python
from pymongo import AsyncMongoClient

client = AsyncMongoClient("mongodb://localhost:27017/?replicaSet=rs0")

async with client.start_session() as session:
    async with await session.start_transaction():
        await order.insert(session=session)
        await Stock.find_one(Stock.sku == "A1").inc(
            {Stock.quantity: -1}, session=session
        )
```

If the block raises an error, the transaction is rolled back and nothing is written. If it ends normally, it is committed.

A call that does not get the `session` is not part of the transaction.

## Rolled-back and retried transactions

A rolled-back raw PyMongo transaction does not auto-revert in-memory `Document` fields (including `beanie_deleted_at` after a soft delete), consistent with [The object after a failed write](atomicity.md#the-object-after-a-failed-write).

In addition, `use_state_management` and `use_revision` update in-memory state (the saved snapshot, `beanie_state.revision_id`, and `beanie_state.lifecycle`) as soon as `save()`, `save_changes()`, `insert()`, `replace()`, or `delete()` returns, **before** the transaction commits. Beanie keeps this explicit and does not install hidden PyMongo session hooks. If the transaction is later aborted or retried on a transient error:

- With `use_state_management = True`, calling `save_changes()` again on the same object sees no diff against the uncommitted snapshot and skips the write.
- With `use_revision = True`, calling `save()` again on the same object sends the uncommitted `beanie_state.revision_id` and fails with `RevisionConflictError`.
- After a rolled-back `insert()`, `beanie_state.lifecycle` is `STORED` even though the document was never committed.

Use one of these two patterns:

1. **Fetch documents inside `session.with_transaction(callback)`** so every automatic retry starts from a fresh read:

```python
async def reserve_stock(session):
    stock = await Stock.find_one(Stock.sku == "A1", session=session)
    stock.quantity -= 1
    await stock.save_changes(session=session)
    await Order(sku="A1").insert(session=session)


async with client.start_session() as session:
    await session.with_transaction(reserve_stock)
```

2. **Reload the document in `except:` after an aborted manual transaction** with `await doc.sync()` (or `await doc.refresh()` / `await Model.get(doc.id)`) before using it again:

```python
async with client.start_session() as session:
    try:
        async with await session.start_transaction():
            stock.quantity -= 1
            await stock.save_changes(session=session)
            await Order(sku="A1").insert(session=session)
    except Exception:
        await stock.sync()  # or await stock.refresh()
        raise
```

## Where to pass the session

Every write and read method takes `session`: `insert()`, `save()`, `replace()`, `set()`, `inc()`, `update()`, `delete()`, `insert_many()`, `find()`, `find_one()`, `get()`, `aggregate()` and the query methods. A `BulkWriter` takes it too, and then every operation of the writer, also a cascade of linked documents (see [Linked documents with a writer](insert.md#linked-documents-with-a-writer)), runs in the transaction. A call that is queued on the writer does not take a `session` itself:

```python
async with BulkWriter(session=session) as writer:
    await Product.insert_one(Product(name="A", price=1), bulk_writer=writer)
```

## Linked documents

With `link_rule=WriteRules.WRITE` or `DeleteRules.DELETE_LINKS` the linked documents are written or deleted in the same session, so they join the transaction. Documents in a list of links are handled one after the other, and the first error stops the rest, because the operations of one session must not overlap. Without a session the writes of the list run concurrently, and the `after` actions of its documents run afterwards, in the order of the list.

## Reads and the cache

A read with a `session` does not use the [query cache](cache.md): it always goes to the database, so it sees what the transaction wrote, and it stores nothing, so it cannot leak a result that is later rolled back.

A write clears the cache when the call returns, before the commit. If other programs read the same model while the transaction is open, clear the cache after the commit:

```python
async with client.start_session() as session:
    async with await session.start_transaction():
        await country.save(session=session)
await Country.clear_cache()      # after the commit
```

See [What the cache does not see](cache.md#what-the-cache-does-not-see).

## Stored files

GridFS is not part of a MongoDB transaction. While `session.in_transaction` is true, document writes and deletes (`save()`, `replace()`, `save_changes()`, `replace_many()`, `delete()`, linked cascades, and `BulkWriter(session=session)`) do not delete old `StoredFile` GridFS bytes before the transaction commits, so an abort or write-conflict retry leaves live committed files intact. Orphaned files left after a committed replacement or delete (or a rolled-back upload) are cleaned up by `StoredFile.remove_orphans()` (see [Files](files.md)).
