# Deleting

The examples use this model:

```python
from beanie import Document


class Product(Document):
    name: str
    price: float
    kind: str = "food"
```

## Delete one document

Call `delete()` on a document you already have. It returns a `WriterResult` (`deleted_count`, and `raw`, the pymongo `DeleteResult`), or `None` when queued on a `BulkWriter`.

```python
product = await Product.find_one(Product.name == "Tony's")
await product.delete()
```

If the document is already gone from the database, nothing happens and `deleted_count` is 0. Calling `delete()` on an unsaved document (`id is None` or a client-assigned id that was never persisted) raises `DocumentNotSavedError`.

To delete without loading the document first, use a find query:

```python
await Product.find_one(Product.name == "Tony's").delete()
```

This deletes the first match only.

## Delete many documents

Call `delete()` on a find query. It deletes every match.

```python
result = await Product.find(Product.kind == "drink").delete()
print(result.deleted_count)
```

The delete is not one atomic step for all the documents: a failure in the middle keeps what was already deleted, and a criterion on a field of a linked document, or `sort`, `skip` and `limit`, make it two steps. See [atomic and non-atomic operations](atomicity.md#every-call-in-one-table) and [update and delete through a link](multi-doc-atomicity.md#update-and-delete-through-a-link).

A query `delete()` takes `hard=True` too. On a class with [soft delete](soft-delete.md) the delete marks the rows and `deleted_count` is the number of rows marked; `hard=True` removes them for good.

A delete of a query refuses the options of the query that have no sense for a write (`projection_model`, `ignore_cache`, `max_time_ms`, the options of a cursor such as `batch_size`): `QueryError` with the code `query_option_refused` at the call, see [Options a write refuses](query-options.md#options-a-write-refuses).

`delete_many()` is another name for the same call on a `find()` query. `delete_one()` is the name on a `find_one()` query.

## Delete everything

```python
await Product.delete_all()
```

This removes all documents of the class. The collection and its indexes stay. On a class with soft delete, `delete_all()` takes `hard=True` and `with_deleted=True`: `Note.delete_all(hard=True, with_deleted=True)` empties the collection. For classes that use [inheritance](inheritance.md), pass `with_children=True` to include the child classes.

`delete_all()` builds the delete and sends nothing, like `find()` does: the request goes out when you `await` the query. The result of the `await` is a `WriterResult` (`deleted_count`, and `raw`, the pymongo `DeleteResult`).

```python
query = Product.delete_all()  # nothing is sent yet
result = await query  # the delete runs here
```

A query that is built and never awaited deletes nothing, and gives a `RuntimeWarning` when it is freed. Pass it to `await`, not to `asyncio.create_task()`.

## Delete with linked documents

By default only the document itself is deleted. To delete the documents it links to as well, pass `link_rule=DeleteRules.DELETE_LINKS`. See [Relations](relations.md#deleting-documents-with-links).

Every linked document runs its own `Delete` actions. `skip_actions` is for your document, `skip_actions_on` reaches the linked ones:

```python
from beanie.fields import DeleteRules
from beanie.actions import SkipActionsOn

await house.delete(
    link_rule=DeleteRules.DELETE_LINKS,
    skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,  # no actions at all
)
```

`SkipActionsOn.OWNER` skips all actions of `house` and leaves those of the linked documents. `skip_actions` together with `skip_actions_on` raises `QueryError`: with `OWNER` as well as with `OWNER_AND_LINKS`, and also with an empty list (`skip_actions=[]`). See [Skip actions](actions.md#skip-actions).

## Soft delete

If you want to keep the data and only hide it, see [Soft delete](soft-delete.md).

## Many deletes in one request

Pass a `BulkWriter` to queue the delete. It is sent when the block ends. See [Inserting](insert.md#many-writes-in-one-request). A delete with a `sort`, `skip` or `limit`, or with a criterion on a linked field, runs in two steps and cannot be queued: with a `bulk_writer` it raises `QueryError` at the call.

```python
from beanie.bulk import BulkWriter

async with BulkWriter() as writer:
    await product.delete(bulk_writer=writer)
```

This works with `link_rule=DeleteRules.DELETE_LINKS` too: the linked documents are not removed when you call `delete()`, they are removed with your document when the writer commits. See [Linked documents with a writer](insert.md#linked-documents-with-a-writer).

## Options

| Argument | Meaning |
|---|---|
| `session` | A pymongo session, to run the delete in a transaction. |
| `hard` | `True` removes the rows for good on a class with [soft delete](soft-delete.md). On a document, a query and `delete_all()`. |
| `with_deleted` | `delete_all()` of a class with soft delete also reaches the rows that are marked. |
| `with_children` | Include child classes of an inheritance family on `delete_all()`. See [Inheritance](inheritance.md). |
| `bulk_writer` | Queue the delete in a `BulkWriter` (returns `None`). |
| `link_rule` | `DeleteRules.DO_NOTHING` (default) or `DeleteRules.DELETE_LINKS`. On a document. |
| `skip_actions` | Skip some [actions](actions.md) for this call. On a document. |
| `skip_actions_on` | `SkipActionsOn.OWNER` skips all actions of the document, `SkipActionsOn.OWNER_AND_LINKS` also those of the linked documents. On a document. |
| `on_hook_error` | Handler called if an action raises an error. On `Document.delete()`. See [Actions](actions.md). |
| any other keyword | Passed to pymongo. |
