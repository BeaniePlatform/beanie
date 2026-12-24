# Relations

A document can point to other documents. Beanie stores such a pointer as a MongoDB `DBRef` and gives it back as a `Link` object. You decide when to load the target.

The examples on this page use these models:

```python
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, Link


class Lock(Document):
    key: str


class Door(Document):
    height: int = 200
    lock: Link[Lock] | None = None


class Window(Document):
    x: int


class House(Document):
    name: str
    door: Link[Door]
    windows: list[Link[Window]] = []


class Home(Document):
    address: str
    residents: list[BackLink["Person"]] = Field(
        default_factory=list,
        json_schema_extra={"original_field": "home"},
    )


class Person(Document):
    name: str
    home: Link[Home]
```

## Declaring links

Annotate a field with `Link[Model]`. The link can be required (`Link[Door]`), optional (`Link[Lock] | None`) or a list (`list[Link[Window]]`). Every class that a link points to must be listed in `document_models` of the same `init_beanie()` call, whether the link names the class (`Link[Door]`) or a string (`Link["Door"]`), in a `BackLink`, or in a list (`Link`/`BackLink` inside a nested `BaseModel` is refused at `init_beanie()` with `ModelError`; see [Links in a nested BaseModel](#links-in-a-nested-basemodel)). A target that is missing raises `LinkTargetNotListedError` at `init_beanie()`, naming the owner, the field and the class, with the hint to add it. A link to a class that is not set up (for example after `close()` of the result) raises `CollectionNotInitializedError` when a model that holds it is dumped, in Python mode (`model_dump()`) and in JSON mode (`model_dump(mode="json")` and `model_dump_json()`); pydantic wraps it in a `PydanticSerializationError`, the cause is the Beanie error.

A link is a declared field. A `DBRef` in an extra field of a model with `extra="allow"` has no declared type: it stays a `DBRef` and is not opened, with or without `fetch_links`.

You can create a link by giving the linked document itself. The document must be saved first, see the next section.

## Saving documents with links

A link stores the id of the target, so the target must exist in the database before the link is saved. If it has no id yet, `insert()` raises `DocumentNotSavedError`.

There are two ways to deal with that. Save the targets first, or let Beanie save them with the document by passing `link_rule=WriteRules.WRITE`:

```python
from beanie.fields import WriteRules

house = House(
    name="Oak street 1",
    door=Door(height=210, lock=Lock(key="k1")),
    windows=[Window(x=1), Window(x=2)],
)
await house.insert(link_rule=WriteRules.WRITE)
```

`WriteRules.WRITE` also writes nested links, here the lock inside the door. The same argument works for `save()` and `replace()`.

The default is `WriteRules.DO_NOTHING`. With it, only the document itself is written. If you changed a linked document in memory, that change is not saved, you need `link_rule=WriteRules.WRITE` on `save()` or `replace()`, or to save the linked document yourself.

### What an insert writes

`insert()`, `create()`, `insert_one()` and `insert_many()` insert the linked documents that are not stored and never change a stored one, also with `link_rule=WriteRules.WRITE` and also through a `BulkWriter`. The owner only links it:

```python
# alice is stored with role "reader"
post = Post.model_validate(
    {"author": {"_id": alice.id, "name": "eve", "role": "admin"}}
)
await post.insert(link_rule=WriteRules.WRITE)
# alice is still "alice", "reader"; the post links her
```

A stored linked document is not validated, runs no action, keeps its state and revision in memory, and the links below it are not followed. To change it, call `save()` on it. Whether a linked document is stored is found by its `_id`. A new one is inserted by one operation that leaves a row stored in the meantime as it is. With a `BulkWriter` the check happens when the call is queued. For a model with Queryable Encryption fields, or a document with a top-level key that is empty, has a dot, is `$` or starts with `$[`, the new document is inserted and a duplicate of its `_id` counts as stored; in a transaction that duplicate raises `DuplicateKeyError`.

A stored linked document that is marked as deleted raises `DocumentNotFoundError`.

A stored back-linked document is not changed, so it does not point to the new owner. Set the link on the child and call `save()` on it:

```python
# person is stored, Home.residents is the back link of Person.home
home = await Home(address="Oak street 2").insert()
person.home = home
await person.save()
```

Two new linked documents cannot be written this way: a time-series document with an `_id` of your own (the collection has no unique id; leave the id unset, or `insert()` it before the owner), and, through a `BulkWriter`, a document with an `_id` of your own and a top-level key that is empty, has a dot, is `$` or starts with `$[`. Both raise `NotSupportedError`.

`save()` and `replace()` with `link_rule=WriteRules.WRITE` write every loaded linked document over its stored row. Do not call them on input that you have not checked: a linked object with the `_id` of another row replaces that row.

`insert_many()` supports `WriteRules.WRITE` too. A write through a `BulkWriter` (`insert_one()`, `replace()`, `save()`) takes it as well: the whole cascade is queued and written at `commit()`. See [Linked documents with a writer](insert.md#linked-documents-with-a-writer).

### Overriding save, insert, replace, delete or restore

A linked document that Beanie writes for another document (`link_rule=WriteRules.WRITE`) is not written through its public `insert()`, `save()` or `replace()`. The same holds for `delete()` with `link_rule=DeleteRules.DELETE_LINKS` and `restore()` with `link_rule=RestoreRules.RESTORE_LINKS`. A method that you override on the linked class runs when you call it yourself, but not in the cascade. `init_beanie` warns once for each such method (for `delete()` and `restore()` the text names their `link_rule` and the `Delete` or `Restore` hook):

```
Child overrides save(). It is called when you save a Child directly, but NOT
when a Child is written as a link by the cascade of another document
(link_rule=WriteRules.WRITE). To run code on every write, use
@before_event(Insert, Save) or @after_event(Insert, Save).
```

Move the code into a hook. A hook runs for a direct write and for a linked document in a cascade, once each:

```python
from beanie import Document
from beanie.actions import Insert, Save, before_event

AUDIT: list[str] = []


class Child(Document):
    name: str

    # was: async def save(self, *args, **kwargs):
    #          AUDIT.append(self.name)
    #          return await super().save(*args, **kwargs)
    @before_event(Insert, Save)
    def audit(self):
        AUDIT.append(self.name)
```

A new linked document is written by an insert and an existing one by a save, so name both events when the code must see every linked document.

## Reading links

A normal query returns links as `Link` objects. They hold the reference, not the target.

```python
house = await House.get(house_id)
type(house.door)  # Link
```

To load targets, pass `fetch_links=True`. Beanie then runs one aggregation query that joins the linked collections.

```python
house = await House.get(house_id, fetch_links=True)
house.door.height  # 210
house.door.lock.key  # "k1"
[window.x for window in house.windows]  # [1, 2]
```

If a target no longer exists, the field keeps its `Link` object instead of a document.

A `Link` or a `BackLink` is not the document. A field or a method of the target read from one raises `LinkNotLoadedError`, which is also an `AttributeError`, so `hasattr` and `getattr(link, "name", None)` still answer. Read with `fetch_links=True`, or load the field with `await house.fetch_link(House.door)`.

```python
house = await House.get(house_id)
house.door.height  # raises LinkNotLoadedError
```

### How deep to load

Linked documents can have links of their own. Beanie follows them up to `max_nesting_depth` levels, 3 by default. The value of the model is a ceiling. Change it in the model settings. A query can only lower it, never raise it: with `max_nesting_depth = 1` a query with `nesting_depth=5` still loads one level. Lower the depth for one query:

```python
# Load the door, but leave the door's lock as a Link
house = await House.get(house_id, fetch_links=True, nesting_depth=1)

# A different depth for each field
await House.find(
    fetch_links=True, nesting_depths_per_field={"door": 1}
).to_list()
```

The model settings are described in [Defining documents](defining-a-document.md#nested-document-depth).

### The order of a list of links

A `list[Link[X]]` that is loaded with `fetch_links=True` keeps the order of the stored list. A target that appears twice in the list gives two equal documents (`first == second`), not one object. A target that is gone or soft deleted does not leave a hole and does not move the others: its place keeps the link. For a list `[c, a, b]` where `a` is deleted, the loaded list is `[C, Link(a), B]`.

### How much of a list of links is loaded

A field that holds a list of links (`list[Link[Window]]`, also optional, and `list[BackLink[Person]]`) is a `LinkList`. It is a `list`, and it keeps its class before and after loading. Two properties tell you how much of it is loaded:

```python
from beanie.fields import LinkList, LinkStatus

house = await House.get(house_id, fetch_links=True)
house.windows.status         # LinkStatus.NOT_FETCHED, PARTIAL or FETCHED
house.windows.fetched_count  # how many items are documents now
```

`fetched_count` counts the items that are documents. It is not `len()`: an item that is still a `Link` is not counted, and a link whose target is gone stays a `Link`, so it is not counted either. For a list of 3 where 2 targets are loaded and 1 is a link, `len()` is 3, `fetched_count` is 2 and `status` is `LinkStatus.PARTIAL`.

| `status` | Meaning |
| --- | --- |
| `LinkStatus.NOT_FETCHED` | No item is a document. |
| `LinkStatus.PARTIAL` | Some items are documents and some are still links. |
| `LinkStatus.FETCHED` | Every item is a document. An empty list is `FETCHED`: nothing is left to load. |

Both properties read the items each time, so they stay right when you add, remove or replace items.

A partial load of a list of forward links keeps a `Link` in the place of every item that is not loaded (see the order above).

A list of back links is a `BackLinkList` (also in `beanie.fields`, a subclass of `LinkList` with the same `status` and `fetched_count`). It is loaded whole or not at all, so its `status` is `NOT_FETCHED` or `FETCHED`, never `PARTIAL`. A list that is not loaded is a `BackLinkList` too (it holds the placeholder `BackLink`, or holds its own default, `[]` or `None`), with `status` `NOT_FETCHED`. An empty one is `NOT_FETCHED` until the document is read with `fetch_links=True` or `fetch_link()` is called, and `FETCHED` after, also when nobody points to the document.

An optional list of back links with the default `None` (`list[BackLink[Room]] | None = None`) stays `None` until it is loaded; without a default it holds the placeholder, as a required list does. A load that finds documents fills the field with a `BackLinkList`. A load that finds nothing leaves it `None`: no empty list is made for an optional field. A required list (`list[BackLink[Room]]`) is always a `BackLinkList`, empty when nobody points to the document.

| Field | Before the load | The load finds documents | The load finds nothing |
| --- | --- | --- | --- |
| required `list[BackLink[Room]]` | `BackLinkList`, `NOT_FETCHED` | `BackLinkList`, `FETCHED` | empty `BackLinkList`, `FETCHED` |
| optional `list[BackLink[Room]] \| None = None` | `None` | `BackLinkList`, `FETCHED` | `None` |

A list that you assign to such a field becomes a `LinkList` (a `BackLinkList` for back links).

### Loading links on a document you already have

To load one link field of a document in memory, use `fetch_link()`. To load all of them, use `fetch_all_links()`.

```python
house = await House.get(house_id)

await house.fetch_link(House.door)
await house.fetch_all_links()
```

`Link` also has its own `fetch()` method. It gives the target document, or the link itself when the target is gone:

```python
door = await house.door.fetch()  # house.door is a Link
same = await Link.fetch_one(
    house.door
)  # the same call, written on the class
```

`Link.fetch_one(link)` is `link.fetch()` called on the class. Use it where you pass a function around, for example to `asyncio.gather`:

```python
doors = await asyncio.gather(*(Link.fetch_one(link) for link in links))
```

`Link.fetch_many(links)` and `Link.fetch_list(links)` load a list of links with one query for each model, and the list may mix models. The result has one item for each item of the list, in the same order. A link whose target is gone, or soft deleted, stays a link in its place. A link met twice gives two equal documents, not one object. `fetch_list` also accepts documents that are already loaded and leaves them as they are:

```python
items = await Link.fetch_list(
    [house.door, already_loaded_door, house.windows[0]]
)
```

The four methods (`fetch`, `fetch_one`, `fetch_many`, `fetch_list`) take the same arguments by name: `fetch_links` (also load the links of the targets), `session`, `with_deleted`, `nesting_depth` and `nesting_depths_per_field` (how deep those links go). `fetch_one(link, ...)` is `link.fetch(...)`.

```python
house = await Link.fetch_one(visit.house, fetch_links=True, nesting_depth=1)
```

All of these take a `session`. Inside a transaction pass it, or the read happens outside the transaction and does not see its uncommitted writes:

```python
async with await session.start_transaction():
    await house.fetch_link(House.door, session=session)
    await house.fetch_all_links(session=session)
    doors = await Link.fetch_many(links, session=session)
```

### Checks on a link value

A required `Link[Target]` field does not take `None`: the document raises a `ValidationError` at the field (at the item for a `list[Link[Target]]`). Use `Link[Target] | None` when the link may be empty. A reference that has a null id is an error too: a cycle cut at a document that was never saved (no id) dumps as a reference with a null id and does not load back. A back link takes a `DBRef` or the `{"$ref", "$id"}` dict as an empty placeholder, so a dump with a cut cycle loads back.

A reference to a document has an id and a collection, and it can come as a dict `{"id": ..., "collection": ...}`, a dict `{"$ref": ..., "$id": ...}` (the JSON shape of a dump), a `DBRef`, a `Link` object or a `DBRef` stored in the database. The collection must be text, and it must be the collection of the target class:

```python
Person(home={"id": home_id, "collection": "Home"})        # fine
Person(home={"id": home_id, "collection": "Houses"})      # ValidationError
```

The error names the model, the field, both collections and the id. The same check runs when a document is read from the database, so a stored `DBRef` to another collection makes the read fail. For a target in a class family the collection of the family counts, for a member of a collection that several classes share the collection of the root. A target class that is not initialized yet is not checked. A `DBRef` that names a database (its third part) must name the database of the target class: a link always reads from the database of its target, so a reference to another database (a `DBRef`, or a `Link` that holds one) is refused with a hint, instead of being read from the wrong place. The database of the target class is the one it uses at that moment, so inside a `Database` block it is the database of the block. See [Links across databases](multiple-databases.md#links-across-databases).

A `Link` that is already made (`Link(DBRef(...), Dog)`) stands in a field `Link[T]` only when its class is `T` or a subclass of `T`; a `Link` of another class, or of a parent class, is refused with a hint when the document is made. Two links are equal when they have the same class and the same id: the reference (collection, database) does not count, and the comparison and `hash()` work before `init_beanie` has run for the class.

If your database holds references with another collection (a renamed collection, a changed class of the field), rewrite them with an update that uses an aggregation pipeline:

```python
await Person.get_pymongo_collection().update_many(
    {"home.$ref": "Houses"},
    [
        {
            "$set": {
                "home": {
                    "$setField": {
                        "field": {"$literal": "$ref"},
                        "input": "$home",
                        "value": "Home",
                    }
                }
            }
        }
    ],
)
```

### Writing links in a dump

`model_dump()`, `model_dump(mode="json")` and `model_dump_json()` are the ones of pydantic: there is no Beanie option and no context key. A link that was fetched is written as the whole document. A link that was not fetched is written in the shape the database stores:

| Link | `model_dump()` | `model_dump(mode="json")` |
|---|---|---|
| fetched | the whole document as a dict | the whole document as a dict |
| not fetched | `DBRef("owners", id)` | `{"$ref": "owners", "$id": "<id as text>"}` |
| empty (`None`) | `None` | `None` |

A document that is already on the way down in the same dump is written as that reference, in both modes, so a cycle ends and nothing raises. The document you dump counts as seen too: if `owner.cars` are loaded and each car links back to `owner`, every car shows `owner` as a reference at once.

```python
owner = await Owner.get(owner_id, fetch_links=True, nesting_depth=2)
data = json.loads(owner.model_dump_json())
# data["cars"][0]["owner"] == {"$ref": "owners", "$id": "..."}
light = await Owner.get(owner_id)
light.model_dump()   # the link fields are DBRef objects
```

Two dumps do not share anything: each starts with an empty way. The documents that are being written are kept in a private variable of the running task (pydantic has no other way to tell a serializer what is written above it), so dumps that run at the same time, in threads or in asyncio tasks, never see each other's way. A dump of links that were not fetched loads back as unfetched links; the older shape `{"id": ..., "collection": ...}` is still accepted when a document is read from JSON. A back link that was not fetched is written as `{"collection": ...}` in the JSON mode, as before.

If you want a light dump of a document whose links are fetched, read it without `fetch_links`, or give the query a projection or a view.

## Filtering and sorting by linked fields

You can use fields of the linked documents in the criteria, but only when `fetch_links=True`. Without it, Beanie does not join the collections, so a read (`find`, `find_one`, `count`, `exists`) with such a criterion raises `QueryError` with the hint to add `fetch_links=True`; it never answers with a silent zero. `update()` and `delete()` (also of `find_one`) are the exception: with such a criterion they read the ids through the links first and then write them. That is two steps, not one atomic write; see [Update and delete through a link](../odm/multi-doc-atomicity.md#update-and-delete-through-a-link).

The write sends the ids in one command, so it has a limit of 500 000 matching documents (the setting `max_linked_ids` of the class, 500 000 by default). Above it, the call raises `QueryError`: narrow the criterion or write in parts. A criterion on the fields of the document itself has no limit, unless the query has `sort()`, `skip()` or `limit()`. Example and the reason (16 MB per command, about 17 bytes per id): [The limit of 500 000 ids](../odm/multi-doc-atomicity.md#the-limit-of-500-000-ids).

```python
tall = await House.find(House.door.height > 205, fetch_links=True).to_list()
```

With `fetch_links=True`, a criterion and a sort on the fields of the document itself run before the links are fetched, so a page (`sort(...).limit(10)`, `paginate()`) looks up the links of its own rows only, not of the whole collection. A criterion or a sort that reads a link (`House.door.height`, `"door.height"`) needs the fetched documents: it runs after the lookups and reads the whole collection. The result is the same.

## Back links

A link points one way. A `BackLink` gives the other direction: it lists the documents that point to this one. In the models above, `Person.home` is a link, and `Home.residents` is the back link.

`original_field` names the link field on the other model (a `Link` field of the target class, by its name or its alias). Another name is an `InitError` at `init_beanie`. A back link is not stored in the database. Beanie finds the documents through the link on the other side.

Pass `default_factory=list` on a `list[BackLink[...]]` field (or `default=None` on an optional `BackLink[...] | None` field) so static type checkers (Pylance, Pyright, mypy) accept `Home(address="123 Main")` without requiring the back-link field; the list still stays `BackLinkList` with `status == LinkStatus.NOT_FETCHED` until fetched:

```python
class Home(Document):
    address: str
    residents: list[BackLink["Person"]] = Field(
        default_factory=list,
        json_schema_extra={"original_field": "home"},
    )
    spouse: BackLink["Person"] | None = Field(
        default=None,
        json_schema_extra={"original_field": "spouse"},
    )
```

Until you load it, the field holds a placeholder `BackLink` object, not documents. Use `fetch_links=True` in the query, or `fetch_link()` on a document:

```python
home = await Home.get(home_id, fetch_links=True)
[person.name for person in home.residents]  # ["Ann", "Bob"]
```

A back link can also be a single document (`BackLink["Person"]`) or optional.

A single back link (`BackLink["Person"]`, not a list) is one to one: if more than one document points back, Beanie takes the first one, the first in the order of the collection, and the document that holds the field comes once, with that match. Use a list of back links (`list[BackLink["Person"]]`) when many documents can point back.

When no document points back, a single back link that is optional (`BackLink["Person"] | None`) is `None` after a load with `fetch_links=True`. `fetch_link()` with no match leaves the field as it is, so a field that was never filled stays `None`. A single back link that is required keeps the placeholder `BackLink` (the same as in Beanie 2, and like a `Link` whose target is gone), and `save()` does not write it.

Without a default, a list of back links holds one placeholder `BackLink` until it is loaded (with `default_factory=list` it starts empty with `status == LinkStatus.NOT_FETCHED`; a single required back link holds a placeholder too). Loaded with `fetch_links=True` or `fetch_link()`, the list holds the documents, and `[]` with `status == LinkStatus.FETCHED` when nobody points here. `save()` never writes the placeholder and never empties a loaded list.

A back link is found by the id of this document, so `fetch_link()` on a document that is not saved yet (no id) fetches nothing and leaves the field as it is: there is nothing stored on this side to query by. A name that is not a field of the class raises `QueryError`, with the class and the name in the message. A field that is not a link raises `QueryError` too, and the message lists the link fields of the class (Beanie 2 ignored such a call without a word).

## Links in a nested BaseModel

`Link` and `BackLink` fields are supported only at the root of a `Document`. Declaring a `Link` or `BackLink` inside a nested `BaseModel` (at any nesting depth, including inside `Optional`, `list`, `dict`, `tuple`, `Union`, or `Annotated`) is refused by `init_beanie()` with a `ModelError` naming the dotted field path and a hint to move the link field to the root of the `Document`.

Automatic wrapping of an assigned `list` into `LinkList` (or `BackLinkList`) also happens in `Document.__setattr__` at the root of a `Document`:

```python
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Link


class Note(Document):
    label: str


class AttachmentPart(BaseModel):
    primary: Link[Note] | None = (
        None  # refused by init_beanie() with ModelError
    )


class Folder(Document):
    notes: list[Link[Note]] = []  # supported: Link at the Document root
```

Place `Link`, `list[Link]`, and `BackLink` fields directly on the `Document` so that `fetch_links=True`, `fetch_all_links()`, `fetch_link()`, `WriteRules.WRITE`, and `DeleteRules.DELETE_LINKS` work consistently.

## Deleting documents with links

By default `delete()` removes only the document. To remove the linked documents too, pass `DeleteRules.DELETE_LINKS`. Nested links are removed as well.

```python
from beanie.fields import DeleteRules

await house.delete(link_rule=DeleteRules.DELETE_LINKS)
```

Beanie does not check whether another document still points to the deleted one. Such links then stay in the database and stay unresolved when you fetch them.
