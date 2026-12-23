# Soft delete

A soft delete does not remove the document. It marks the document as deleted, and normal queries stop returning it. Use it when you may need the data later.

## Define a model

Soft delete is a setting of the class, like `use_revision`. Set `use_soft_delete = True` in `Settings`. Beanie adds a hidden field `beanie_deleted_at` to the class when it is initialized. It is `None` while the document is live, and it is not in `model_dump`, the repr or the schema. The names `deleted_at` and `revision_id` are never taken by Beanie, so they are free for fields of your own, with or without the setting, except that `init_beanie(v2_compatibility=True)` refuses a field named `deleted_at` on a class with `use_soft_delete = True`, and a field named `revision_id` on a class with `use_revision = True` (that mode stores the key under this name; rename the field or set `Settings.deleted_key` or `Settings.revision_key`); the prefix `beanie_` is reserved. The row stores the mark under `_deleted_at`; `init_beanie(v2_compatibility=True)` stores it under the 2.x name `deleted_at`, and `Settings.deleted_key = "gone"` names any key you want (a setting beats the flag). Read the mark of a document with `note.beanie_state.deleted_at` (or ask `note.is_deleted()`), the same in every case, and in a query through the class: `Note.beanie_state.deleted_at`.

```python
from beanie import Document, DocumentConfig


class Note(Document):
    text: str

    beanie_config = DocumentConfig(use_soft_delete=True)
```

A subclass inherits `use_soft_delete` from its parent `Settings` even when it declares its own `Settings` (unless it explicitly sets `use_soft_delete = False`).

`DocumentWithSoftDelete` of Beanie 2 is removed in 3.0 (no alias): replace the base class with `Document` and add the setting.

## Delete

`delete()` sets `_deleted_at` to the current time (UTC) on the row and nothing else of it: the other fields of the row are not written, so a change that another writer made in the meantime stays. The row stays in the database and the object is refreshed from it, so a change you made on the object and did not save is dropped (call `save()` first if you want it kept). `delete()` returns a `WriterResult` whose `deleted_count` is the number of rows marked (`1`, or `0` when the row is already gone or was marked already) and whose `raw` is a `DeleteResult` that Beanie builds from the mark; with a `bulk_writer` it returns `None` (the write is queued). On a client with `w=0` the result has `acknowledged=False` and no count, and there is no error. With a `bulk_writer` the object gets the mark when `commit()` has applied the write; if the write fails the object is not marked, and a second `delete()` tries again. On a class with `use_revision`, soft `delete()` does not check the current revision (so a stale copy will not raise `RevisionConflictError`), but it writes a new revision.

A soft delete is a delete for actions: it runs the `Delete` actions (`@before_event(Delete)` and `@after_event(Delete)`), the same as a normal delete. It does not run `Save` or `Update` actions. `delete(hard=True)` runs the `Delete` actions too.

```python
note = await Note(text="a").insert()
await note.delete()

note.is_deleted()   # True
note.beanie_state.deleted_at     # datetime(...)
```

## Reading

These queries skip deleted documents:

```python
await Note(text="b").insert()

await Note.find().to_list()        # only "b"
await Note.find_all().to_list()    # only "b"
await Note.count()                 # 1
await Note.distinct("text")        # ["b"]
await Note.find_one(Note.text == "a")  # None
await Note.get(note.id)            # None
```

To read deleted documents too, pass `with_deleted=True`. Every read method takes it: `find`, `find_one`, `find_many`, `find_all`, `get`, `count`, `distinct`, `aggregate`, `sum`, `avg`, `min`, `max`, `search`, `vector_search`, `rank_fusion` and `find_similar`. It takes the same arguments as without it.

```python
everything = await Note.find_many(
    with_deleted=True
).to_list()  # "a" and "b"
one = await Note.find_one(
    Note.text == "a", with_deleted=True
)  # the deleted note
await Note.get(note.id, with_deleted=True)  # the deleted note
await Note.count(with_deleted=True)  # 2
```

Vector search works on a model with soft delete without extra setup. Atlas filters a vector search only on fields that its index lists, and a model with soft delete filters on the stored key of the mark (`_deleted_at` by default; with `v2_compatibility=True` it is the 2.x name, and `Settings.deleted_key` names any key), so `init_beanie` adds that stored key to the filters of every vector index of such a model (`VectorIndex`, `AutoEmbedIndex` and `Vector` annotations). The index in Atlas has one more filter field than your code lists. Your `Settings` stays as you wrote it. `Note.search_indexes()` returns the indexes as `init_beanie` builds them, with the stored key already in `filters`; a filter you wrote by hand with the same name is kept once.
A [Frame](../frame/index.md#soft-delete) of the model leaves the deleted documents out too; to see them, start it from `Note.find(with_deleted=True).frame()`.

A link to a soft deleted document is not loaded: the field keeps its `Link`, as for a document that is gone (`Link.fetch()`, `fetch_one()`, `fetch_many()` and `fetch_list()` return the `Link` itself). `find()` of the model itself does not return it. To load the deleted target, pass `with_deleted=True`. See [Relations](relations.md).

To read only the deleted ones, filter on the stored key through the class, `Note.beanie_state.deleted_at` (the name `deleted_at` itself is free for your own field):

```python
deleted = await Note.find_many(
    Note.beanie_state.deleted_at != None, with_deleted=True
).to_list()  # "a"
```

`with_deleted=True` on a model without soft delete is never an error: the model is read as usual. With `fetch_links` it also brings the deleted documents that a link points to, so `Order.find(with_deleted=True, fetch_links=True)` shows the deleted customers of a plain `Order`.

`with_deleted=True` works the same with `fetch_links=True`: `find_one` and `get` find a deleted document and load its links, as `find(...).first_or_none()` and `find(...).to_list()` do. With `fetch_links=True` and `with_deleted=True`, soft-deleted linked documents are loaded too; without `with_deleted=True`, a link to a soft-deleted document keeps its `Link`.

## Delete for real

`delete(hard=True)` removes the row, also when it is soft deleted already. It returns a `WriterResult` (`deleted_count`, `raw`). For a class with soft delete, `delete()` of a query gives a `WriterResult` whose `raw` is a `DeleteResult` that Beanie builds from the update that marked the rows (`deleted_count` is the number of rows marked). On a class without soft delete `hard=True` changes nothing: `delete()` already removes the row.

```python
await note.delete(hard=True)
```

## Delete with a query

A delete on a query is a soft delete too: it sets `_deleted_at` on the matching documents and keeps the rows.

```python
await Note.find(Note.text == "c").delete()   # _deleted_at is set, rows stay
await Note.delete_all()                      # the same for every document
```

Finding and deleting are two separate things. `with_deleted=True` only decides what a query finds. `hard=True` only decides whether what was found is removed for real. There is no `soft_delete` method, a soft delete is what `delete()` does.

```python
await Note.find(Note.text == "c").delete(
    hard=True
)  # live notes with "c", removed from the database
await Note.find(
    Note.text == "c", with_deleted=True
).delete()  # marks them, notes that are deleted already stay as they are
await Note.find(Note.text == "c", with_deleted=True).delete(
    hard=True
)  # live and deleted ones, removed
await Note.delete_all(hard=True)  # every live note, removed
await Note.delete_all(
    hard=True, with_deleted=True
)  # the collection is empty
```

A soft delete leaves a deleted document as it is, so its `_deleted_at` keeps the time of the first delete. `hard=True` on a model without soft delete does nothing special: there `delete()` already removes the documents. `update_all()` takes `with_deleted=True` too, to update the deleted documents as well.

## Restore

`restore()` brings a deleted document back. It clears `_deleted_at` on the row and writes nothing else of the document (the object is refreshed from the row, so an unsaved change on it is dropped), and the find methods see the document again. A document that is not deleted stays as it is. It runs the `Restore` hooks (`@before_event(Restore)`, `@after_event(Restore)`, see [Actions](actions.md)), as `delete()` runs the `Delete` hooks.

```python
await note.restore()
note.is_deleted()   # False
```

To restore many documents, call `restore()` on a query that sees deleted documents. It is one update, the mirror of `delete()` on a query. Only deleted documents match, so the result counts what came back.

```python
result = await Note.find(Note.text == "old", with_deleted=True).restore()
result.modified_count  # how many were restored
await Note.find_one(
    Note.text == "a", with_deleted=True
).restore()  # one document
```

A query without `with_deleted=True` hides the deleted documents, so `restore()` on it raises `QueryError` that names the fix. On a class without `use_soft_delete`, `restore()` raises `SoftDeleteNotEnabledError` (a `QueryError`, so a `BeanieError`) that says to set the setting, on a document and on a query alike; `is_deleted()` gives `False` there.

A second `delete()` on a deleted document does nothing: no write, no Delete action, and `_deleted_at` keeps the time of the first delete.

### Restore the linked documents

`restore(link_rule=RestoreRules.RESTORE_LINKS)` brings the loaded linked documents back too. The default is `RestoreRules.DO_NOTHING`: only the document itself comes back, like `delete()` without `link_rule`. Load the links with `fetch_links=True` and `with_deleted=True` (a marked linked document is left out of a normal load):

```python
from beanie.fields import RestoreRules

note = await Note.get(note_id, fetch_links=True, with_deleted=True)
await note.restore(link_rule=RestoreRules.RESTORE_LINKS)
```

Every loaded linked document of a class with soft delete that is marked is restored; one that is live, and one whose class has no soft delete, is left as it is. A link that was not loaded is not touched. The cascade goes as deep as the links were loaded, each document once. `restore()` runs the `Restore` hooks of every document it brings back (the hooks of the owner wrap those of the linked documents, as for `delete()`), and no Save, SaveChanges or Update hooks; `skip_actions` and `skip_actions_on` work as they do for `delete()` (see [Actions](actions.md)). With `bulk_writer` the whole cascade is queued and applied at `commit()`.

## Writing a deleted document

A search finds a deleted document only with `with_deleted=True`. A write is not a search: `save()`, `save_changes()`, `update()`, `set()`, `inc()`, `current_date()`, `replace()`, `replace_many()` and `refresh()` work on the row the search found and have no search logic of their own. So a deleted document is not found by them unless you say so, and each of them takes `with_deleted=True`:

```python
await note.delete()
await (
    note.save()
)  # DocumentNotFoundError: marked as deleted, pass with_deleted=True
await note.save(with_deleted=True)  # works; the document stays deleted
await (
    note.restore()
)  # brings it back (restore() looks for deleted rows itself)
```

`replace_many()` without it raises `ReplaceError` for a deleted row, as for a row that is not there. A class without soft delete is not affected by the parameter. `fetch_all_links()` follows the same rule: it raises `DocumentNotFoundError` when the row of the document is not found (a deleted one), and `fetch_all_links(with_deleted=True)` loads the links.

## Delete the linked documents

By default `delete()` marks only the document you call it on. Linked documents stay as they are. To handle them too, pass `link_rule=DeleteRules.DELETE_LINKS` and load the links first with `fetch_links=True`:

```python
from beanie.fields import DeleteRules

note = await Note.find_one(Note.text == "a", fetch_links=True)
await note.delete(link_rule=DeleteRules.DELETE_LINKS)
```

The cascade follows the kind of each linked document:

| Linked document | What happens |
|---|---|
| its class has soft delete | it is marked deleted and stays in its collection |
| its class has no soft delete | it is removed for good |

The note itself is marked deleted. Example: a note links to a tag (a soft delete model) and to a comment (a normal model). After `delete(link_rule=DeleteRules.DELETE_LINKS)` on the note, loaded with `fetch_links=True`, the note and the tag are marked deleted, and the comment is gone. `find()` no longer returns the note and the tag, `find(with_deleted=True)` returns them.

What counts as a link: a single link, every link in a list of links, and the documents that link back to this one (back links), when they are loaded. A link that is `None` is skipped. A link that was not loaded is not touched. The cascade goes as deep as the links were loaded. Documents that link to each other end the cascade, each one is handled once.

Every document does what its own `delete()` does, so the `Delete` actions of each linked document run. `skip_actions` is for the document you call `delete()` on only, the linked documents run their own actions; `skip_actions_on=SkipActionsOn.OWNER_AND_LINKS` skips the actions of the linked documents too. `session` is used for every write of the cascade.

With `bulk_writer` the whole cascade is queued when you call `delete()`: nothing is marked or removed before `commit()`. See [Linked documents with a writer](insert.md#linked-documents-with-a-writer). `delete(link_rule=DeleteRules.DELETE_LINKS, hard=True)` removes every linked document for good, also those that have soft delete and those that are marked already, and can be queued in the same way. A class without soft delete may start such a cascade: `order.delete(link_rule=DeleteRules.DELETE_LINKS, hard=True)` removes the order and its (marked) customers for good.

### Why it works this way

1. `delete()` of the note is idempotent. A note that is marked deleted already stays as it is: nothing is written and its own `Delete` actions do not run.
2. The cascade works on the links that are loaded (`fetch_links=True`). A link that was not loaded is not touched, because the document does not know it.
3. The cascade follows the kind of the linked document: marked if its class has soft delete, removed for good if not. You decide once, in the class, how its documents are deleted.
4. A repeated `delete(link_rule=DeleteRules.DELETE_LINKS)` on a note that is marked already finishes the cascade for links that appeared later.

Example of point 4: a note is marked deleted. Later a tag is linked to it. You load the note with `fetch_links=True` and call `delete(link_rule=DeleteRules.DELETE_LINKS)` again. The tag is marked deleted. The note is not written again, and the `Delete` actions of the note do not run, those of the tag do. A comment of a normal model linked to the note would be removed. A link that was not loaded stays as it is.

`skip_actions` with a cascade:

```python
from beanie.actions import Before

# the before action of the note is skipped, the before action of the tag runs
await note.delete(
    link_rule=DeleteRules.DELETE_LINKS,
    skip_actions=[Before],
)

# no action of the note and none of the linked documents
from beanie.actions import SkipActionsOn

await note.delete(
    link_rule=DeleteRules.DELETE_LINKS,
    skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
)
```

`skip_actions_on=SkipActionsOn.OWNER` skips all actions of the note only. `skip_actions` together with `skip_actions_on` raises `QueryError`: with `OWNER` as well as with `OWNER_AND_LINKS`, and also with an empty list (`skip_actions=[]`). A linked document that is marked already is left out in every mode. `delete(hard=True)` takes the same arguments.

## Other methods

`delete()` accepts the same `session`, `bulk_writer`, `link_rule`, `skip_actions` and `skip_actions_on` arguments as the normal `delete()`. Without `link_rule=DeleteRules.DELETE_LINKS` it marks the document and does not touch linked documents.

## Rolled-back transactions

When `delete(session=session)` runs inside a raw PyMongo transaction that is later rolled back, the database row stays live, but Beanie does not auto-revert in-memory `Document` fields (including `beanie_deleted_at`), consistent with [The object after a failed write](atomicity.md#the-object-after-a-failed-write). After a rollback, call `await note.refresh()` or reload the document with `await Note.get(note.id)` before using it again.
