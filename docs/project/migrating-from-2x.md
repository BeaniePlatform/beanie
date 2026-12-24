# Migrating from 2.x

This guide covers everything you need to upgrade a project from Beanie 2.2.0 to Beanie 3.0. Start with the **Quick Upgrade Checklist** and **Data Compatibility** warning below, then review the **Breaking Changes by Topic** overview and the detailed reference sections. Entries marked **Silent** change behavior without raising an error - read those first.

!!! warning "Data compatibility: `_deleted_at` and `_revision_id`"
    Beanie 2.x stored soft-delete timestamps under `deleted_at` and revision tokens under `revision_id`. Beanie 3.0 stores them under `_deleted_at` and `_revision_id` by default.

    Before starting a 3.0 writer on an existing 2.x database, either:

    1. Run `beanie compat check` followed by `beanie compat upgrade` and `beanie migrations run` to rename the stored keys safely, **or**
    2. Pass `v2_compatibility=True` to `init_beanie()` to keep reading and writing the 2.x key names during a staged rollout.

    Starting a 3.0 writer without upgrading (or setting `v2_compatibility=True`) treats 2.x soft-deleted rows as live, and a 3.0 `save()` or `replace()` on such a row permanently erases its `deleted_at` mark. See [Upgrading the stored keys: `beanie compat`](#upgrading-the-stored-keys-beanie-compat) for the exact commands.

## Quick Upgrade Checklist

1. **Upgrade runtime and driver**: Move to Python 3.11+, MongoDB 6.0+, `pydantic>=2.7`, `pymongo>=4.18.3` (`AsyncMongoClient`, replacing `motor`), and install the matching `beanie-core` wheel. Review the Beanie 3.x [Licensing](licensing.md) (BSL 1.1; Beanie 2.x stays Apache-2.0).
2. **Check stored 2.x data**: Run `beanie compat check --models yourapp.models` (or enable `init_beanie(..., v2_compatibility=True)` while transitioning) so `_deleted_at` and `_revision_id` keys stay intact.
3. **Run the key upgrade migration**: Stop 2.x writers, generate the migration with `beanie compat upgrade --models yourapp.models --out migrations`, review it, and apply it with `beanie migrations run --out migrations`.
4. **Update imports, queries, and exception handlers**: Run `python -W error::DeprecationWarning -m pytest` to catch moved imports (`beanie.fields`, `beanie.actions`, `beanie.exceptions`, ...), update `init_beanie(database, document_models, ...)` to pass flags by name, chain immutable queries, and review `except` clauses for `BeanieError` / `StoredDataError` / `...DriverError`.
5. **Verify indexes and views**: Check `Optional[Indexed(...)]` / `Indexed(...) | None` collections for duplicates (see [Optional indexed fields upgrade](../odm/indexed-optional-upgrade.md)) and pass `on_view_change=ViewChange.RECREATE` or `ViewChange.WARN` if stored MongoDB views differ from your `View` definitions.

## Breaking Changes by Topic

### 1. Initialization, Driver & Views

- **`motor` removed**: Use `pymongo.AsyncMongoClient` (`pymongo>=4.18.3`) and the companion `beanie-core` Rust wheel.
- **Keyword-only `init_beanie` flags**: `document_models` is the second positional parameter; `connection_string` and all flags (`allow_index_dropping`, `v2_compatibility`, `on_view_change`, ...) are keyword-only.
- **Strict startup validation**: Duplicate initialized `Document` class names, bare `id: Any`, nested `Annotated[T, Indexed(T, ...)]`, and non-`is_root` subclasses omitting `Settings.name` under a named ancestor now raise `InitError` or `ModelError`.
- **Field names of methods**: A `Document` field named like one of its methods (`count`, `save`, `find`, ...) raises `InitError`; rename it and keep the stored name with `Field(alias=...)`.
- **View drift detection**: `init_beanie()` defaults to `on_view_change=ViewChange.RAISE` (`ViewChangedError`) when a stored view differs from its declared `View` class.

=== "Beanie 2.x"

    ```python
    from motor.motor_asyncio import AsyncIOMotorClient
    from beanie import init_beanie

    client = AsyncIOMotorClient("mongodb://localhost:27017")
    await init_beanie(client.shop, [Order], True)
    ```

=== "Beanie 3.0"

    ```python
    from pymongo import AsyncMongoClient
    from beanie import init_beanie
    from beanie.documents import ViewChange

    client = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(
        client.shop,
        [Order],
        allow_index_dropping=True,
        on_view_change=ViewChange.RECREATE,
    )
    ```

### 2. Documents, Fields & Writes

- **`Document.save()` replaces the whole document** (**Silent**): Keys not declared on the model are dropped on `save()`. Use `save_changes()` or `update()` for partial writes.
- **Immutable `_id` / `id`**: `Document.set()` and `Document.update()` refuse expressions that modify `_id` or `id` with `QueryError`.
- **`WriterResult` return type**: Write calls return `WriterResult` instead of raw PyMongo result objects.
- **`StoredDataError` on corrupt rows**: Invalid database rows raise `StoredDataError` (wrapping `pydantic.ValidationError` as `__cause__`).
- **`Sensitive[T]` on auth hashes**: `User.password_hash` and `Token.secret_hash` are `Sensitive[str]` and redact in `repr()`, JSON, and HTTP responses; call `.reveal()` when reading the raw hash.
- **Structured document namespaces**: State, model metadata, links, and class-family helpers live under `doc.beanie_state`, `Model.beanie_model`, `doc.beanie_links`, and `Model.beanie_family`.

=== "Beanie 2.x"

    ```python
    # save() sent an upserting $set of declared fields
    await doc.save()
    changes = doc.get_changes()
    raw_hash = user.password_hash
    ```

=== "Beanie 3.0"

    ```python
    # Use save_changes() or update() to preserve undeclared keys
    await doc.save_changes()
    changes = doc.beanie_state.changes()
    raw_hash = user.password_hash.reveal() if user.password_hash else None
    ```

### 3. Queries, Operators & Aggregations

- **Immutable queries** (**Silent**): Every query step (`find()`, `sort()`, `skip()`, `limit()`, `project()`) returns a new query object; bare calls without assignment do nothing.
- **The key `id` in a dict**: A dict filter or update with the key `id` raises `QueryError` (the id is stored as `_id`), unless a field is stored under the name `id`.
- **No truthiness on queries or expressions**: Evaluating `bool(query)` on an unawaited async query or `bool(Model.field == value)` raises `QueryError`.
- **`sort` / `skip` / `limit` on writes**: `update()`, `delete()`, and `upsert()` on a query with `sort`/`skip`/`limit` now apply only to the selected documents.
- **No `upsert=True` on `Document.update()`**: Instance `doc.update(..., upsert=True)` raises `UsageError`; use `doc.save()` or `Model.find_one(...).upsert(...)`.
- **Copied pipelines & immutable operators**: `aggregate()` copies the passed pipeline list; operator instances cannot be mutated after creation; query options are keyword-only.

=== "Beanie 2.x"

    ```python
    q = Product.find(Product.price > 10)
    q.limit(5)  # mutated q in place
    items = await q.to_list()
    ```

=== "Beanie 3.0"

    ```python
    q = Product.find(Product.price > 10).limit(5)
    items = await q.to_list()
    ```

### 4. Soft Delete, Revisions & State Management

- **Underscore stored keys**: Soft delete uses `_deleted_at` and revisions use `_revision_id` (or `v2_compatibility=True` / `beanie compat upgrade`).
- **Unified soft delete**: `DocumentWithSoftDelete` is removed; set `Settings.use_soft_delete = True`. `find(...).delete()` soft-deletes by default; pass `hard=True` for permanent deletion.
- **Stale-copy soft delete**: Calling `delete()` on a stale copy of a soft-delete model with `use_revision=True` writes only the delete mark and a new revision without raising `RevisionIdWasChanged`, returning `WriterResult(deleted_count=0)` if already gone.
- **Inherited safety flags**: Child `Document.Settings` classes inherit `use_soft_delete`, `use_revision`, `use_state_management`, and `validate_on_save` from ancestor `Settings` unless overridden.

=== "Beanie 2.x"

    ```python
    from beanie import DocumentWithSoftDelete

    class Note(DocumentWithSoftDelete):
        title: str
    ```

=== "Beanie 3.0"

    ```python
    from beanie import Document

    class Note(Document):
        title: str

        class Settings:
            use_soft_delete = True
    ```

### 5. Links, BackLinks & Relations

- **All link targets must be listed**: Every class referenced by `Link[T]` or `Link["T"]` must be passed to `init_beanie()`, or startup raises `LinkTargetNotListedError`.
- **Missing targets in `list[Link[...]]`** (**Silent**): `find`/`get` with `fetch_links=True` keeps an unfetched `Link` placeholder when a target document no longer exists (2.2.0 dropped it).
- **`BackLink[Child]` class filtering**: Back-links respect the declared target class filter.
- **JSON `by_alias=True` dump** (**Silent**): Fetched linked documents serialize their id key as `_id` in JSON dumps with `by_alias=True` (2.2.0 wrote `id`).

=== "Beanie 2.x"

    ```python
    # Missing targets in list[Link[Tag]] were silently dropped
    doc = await Post.get(post_id, fetch_links=True)
    names = [tag.name for tag in doc.tags]
    ```

=== "Beanie 3.0"

    ```python
    from beanie.fields import Link

    # Filter unresolved Link placeholders before reading attributes
    doc = await Post.get(post_id, fetch_links=True)
    names = [tag.name for tag in doc.tags if not isinstance(tag, Link)]
    ```

### 6. Migrations & CLI

- **Parentheses required on `@iterative_migration()`**: Writing bare `@iterative_migration` without parentheses raises `MigrationDefinitionError`.
- **Return `None` from iterative migrations**: Returning a non-`None` value raises `MigrationDefinitionError` instead of silently discarding the return value.
- **Atomic lease lock**: `beanie migrations run` coordinates concurrent runners with the `_beanie_migrations_lock` collection.
- **CLI option rename**: Use `--out` instead of deprecated `-p` / `--path` on `beanie migrations new` and `beanie migrations run`.

=== "Beanie 2.x"

    ```python
    from beanie import iterative_migration

    class Forward:
        @iterative_migration
        async def migrate(self, input_document: Old, output_document: New):
            output_document.name = input_document.title
            return output_document
    ```

=== "Beanie 3.0"

    ```python
    from beanie.migrations import iterative_migration


    class Forward:
        @iterative_migration()
        async def migrate(
            self, input_document: Old, output_document: New
        ) -> None:
            output_document.name = input_document.title
    ```

### 7. Exceptions & Error Hierarchy

- **Single `BeanieError` hierarchy**: All Beanie exceptions inherit from `BeanieError` (`UsageError`, `NotFoundError`, `StateError`, `ExternalError`, `AccessError`) and carry an actionable `beanie_hint`.
- **Dedicated error types**: `StoredDataError`, `UsageError`, `QueryError`, `InitError`, `ModelError`, `ViewChangedError`, `NoKeysError`, and `RemovedNameError` replace bare builtin exceptions (while keeping standard builtin bases where appropriate so existing `except ValueError` / `except TypeError` blocks keep working).
- **Driver error wrappers**: PyMongo errors raised inside the ODM arrive as `...DriverError` subclasses (both `ExternalError` and the PyMongo exception class), with the original driver error in `__cause__`.

=== "Beanie 2.x"

    ```python
    from beanie.exceptions import DocumentNotFound, RevisionIdWasChanged
    ```

=== "Beanie 3.0"

    ```python
    from beanie.exceptions import (
        BeanieError,
        DocumentNotFoundError,
        RevisionConflictError,
        StoredDataError,
        UsageError,
        ViewChangedError,
    )
    ```

---

# Detailed Migration Reference

The sections below list every change in full detail: Parts A through D organize changes by kind (breaking changes, removals/renames, stricter checks, and changed results), followed by Reference Sections 1 through 10 by topic (complete import maps, error tables, and compatibility commands).

## A. Breaking changes

These changes can stop a program or change what it does. Read them first. An entry marked **Silent** changes the result and raises nothing.

### Document.save() replaces the whole row and drops undeclared keys (**Silent**)

Who hits it: collections written by more than one program, or rolling deploys where an older binary calls `save()` on rows written by a newer one.

Old (2.2.0):

```python
# save() sent an upserting $set of declared fields; undeclared keys stayed in MongoDB.
await doc.save()
```

New (3.0):

```python
# save() replaces the whole document and drops undeclared keys.
# Use save_changes() or update() for partial writes:
await doc.save_changes()
```

What to do: use `save_changes()` or `update()` when preserving undeclared keys in shared collections.

### Query `==` and `!=` expressions have no truth value

Who hits it: code that evaluates `bool(Model.field == value)`, writes `if Model.field == value:`, or combines query expressions with Python `and` / `or` instead of `&` / `|`.

Why this changed: the original 2.2.0 behavior was a silent bug. `Product.price == 10` builds a query expression object (`Eq`), not a boolean - so in Python it was always truthy. Writing `Product.find(Product.price == 10 and Product.in_stock == True)` silently dropped the `price == 10` filter, and `if Product.price == 10:` always took the `True` branch. Raising `QueryError` in 3.0 catches this bug immediately instead of running the wrong query.

Old (2.2.0):

```python
bool(
    Product.price == 10
)  # always True (silent bug); `a == 1 and b == 2` dropped `a == 1`
```

New (3.0):

```python
bool(Product.price == 10)   # raises QueryError
```

What to do: pass comparison expressions to `find()` or combine them with `&` / `|` / `And(...)` / `Or(...)`; use `str(Model.field)` to compare a field name against text.

### Initialized Document model class names must be unique

Who hits it: applications that initialize two distinct `Document` classes with the same `__name__` (for example from two different modules).

Old (2.2.0):

```python
# Two Document classes with the same __name__ could be passed to init_beanie().
await init_beanie(database=db, document_models=[mod_a.Item, mod_b.Item])
```

New (3.0):

```python
# init_beanie() requires initialized Document class names to be unique;
# duplicate class names raise InitError / ModelError.
```

What to do: give each initialized `Document` model a distinct class name.

### Document.update(..., upsert=True) is refused

Who hits it: code that passes `upsert=True` to an instance `doc.update(...)`.

Old (2.2.0):

```python
await doc.update({"$set": {"name": "a"}}, upsert=True)
```

New (3.0):

```python
await doc.update({"$set": {"name": "a"}}, upsert=True)  # raises UsageError
await doc.save()  # or Model.find_one(...).upsert(...)
```

What to do: call `await doc.save()` or `await Model.find_one(...).upsert(...)` instead.

### Strict `bool` flags: `hard=`, `ignore_revision=`, `allow_index_dropping=`, `skip_indexes=`

Who hits it: code that passes a non-`bool` value (such as `"false"`, `"no"`, `1`, `0`, or `None`) to `hard=`, `ignore_revision=`, `allow_index_dropping=`, or `skip_indexes=`.

Old (2.2.0):

```python
# Evaluated by Python truthiness: "false" was truthy!
await init_beanie(
    database=db, document_models=[Note], allow_index_dropping="false"
)
await note.delete(hard=1)
await note.save(ignore_revision="no")
```

New (3.0):

```python
# Non-bool values for hard=, ignore_revision=, allow_index_dropping=, or skip_indexes=
# raise UsageError with a hint instead of evaluating by Python truthiness.
await init_beanie(
    database=db,
    document_models=[Note],
    allow_index_dropping=False,
    skip_indexes=False,
)
await note.delete(hard=True)
await note.save(ignore_revision=False)
```

What to do: pass an explicit `True` or `False` `bool` to `hard=`, `ignore_revision=`, `allow_index_dropping=`, and `skip_indexes=`.

### `Document.set()` and `Document.update()` refuse writes to `_id` / `id`

Who hits it: code that passes an update targeting `_id` or the Python `id` alias (via `$set`, `$unset`, `$rename`, or an update pipeline stage) to `Document.set(...)` or `Document.update(...)`.

Old (2.2.0):

```python
# Mutated self.id in memory before MongoDB rejected the _id change.
await doc.set({"_id": new_id})
await doc.update({"$set": {"id": new_id}})
```

New (3.0):

```python
# Document.set(...) and Document.update(...) refuse expressions targeting _id or id
# (including $set, $unset, $rename, and pipeline stages) with QueryError (UsageError) and a hint.
await doc.set({"_id": new_id})  # raises QueryError
```

What to do: do not modify `_id` in place; insert a new document with the desired `id` and delete the old one if a key must change.

### The key `id` in a dict filter or update raises `QueryError`

Who hits it: code that writes the text `"id"` (or a path that starts with it, such as `"id.tenant"`) as a key of a dict filter or of an update, also inside `$and`, `$or` and `$nor`, while no field of the model is stored under the name `id`.

Old (2.2.0):

```python
# The key went to MongoDB as written: it matched nothing, and an update
# added a field named "id" to the rows.
await Product.find_one({"id": product.id})  # None
await Product.find_all().update({"$set": {"id": product.id}})
```

New (3.0):

```python
await Product.find_one({"id": product.id})  # raises QueryError
```

What to do: write `"_id"` or the model field, for example `Product.id == product.id`.

Rows that 2.x updates gave a stray `id` field keep it. You can remove it with the driver collection, once, but only in a collection where **no** model stores a field as `id`: a collection can be shared (a child of an `is_root` model, or another model with the same collection name), and the clean-up would delete the data of that field. List every model of the collection in `models`; the check leaves the collection alone if one of them stores `id`:

```python
# every model that reads or writes this collection, children included
models = [Product]
if not any(
    (field.alias or name) == "id"
    for model in models
    for name, field in model.model_fields.items()
):
    await Product.get_pymongo_collection().update_many(
        {"id": {"$exists": True}}, {"$unset": {"id": ""}}
    )
```

### A field with the name of a Document method stops init_beanie

Who hits it: a `Document` with a field named like one of its methods, such as `count`, `save`, `insert`, `find`, `set`, `delete`, `max` or `min`.

Old (2.2.0):

```python
class Counter(Document):
    count: int = 0


await init_beanie(database, [Counter])  # accepted
await Counter.count()  # TypeError: the field stands where the method was
```

New (3.0):

```python
await init_beanie(database, [Counter])  # raises InitError
```

What to do: rename the field and keep the stored name with an alias, so that the data needs no migration: `total: int = Field(default=0, alias="count")`.

### Evaluating `bool(query)` on an unawaited async query raises `QueryError`

Who hits it: code that checks truthiness of an unawaited async query object (`FindOne`, `FindMany`, `UpdateOne`, `UpdateMany`, `DeleteOne`, `DeleteMany`, `ReplaceOne`, `AggregationQuery`), such as `if Model.find_one(...):`.

Old (2.2.0):

```python
# Missing await silently evaluated as True!
if Product.find_one(Product.name == "Tea"):
    ...
```

New (3.0):

```python
bool(
    query
)  # raises QueryError (UsageError) with an `await` hint on FindOne, FindMany,
# UpdateOne, UpdateMany, DeleteOne, DeleteMany, ReplaceOne, and AggregationQuery
if await Product.find_one(Product.name == "Tea"):
    ...
```

What to do: `await` the query before testing its result in boolean context.

### `@iterative_migration` functions must return `None`

Who hits it: `@iterative_migration` functions that return a non-`None` value (such as returning `output_document` or a newly constructed model) instead of mutating `output_document` in place.

Old (2.2.0):

```python
@iterative_migration()
async def migrate(self, input_document: OldDoc, output_document: NewDoc):
    return NewDoc(
        title=input_document.name
    )  # return value was silently ignored; defaults were written
```

New (3.0):

```python
@iterative_migration()
async def migrate(self, input_document: OldDoc, output_document: NewDoc):
    output_document.title = input_document.name
    # Returning a non-`None` value now raises MigrationDefinitionError with a hint
    # before any database write instead of silently overwriting rows with model defaults.
```

What to do: assign converted fields onto `output_document` and return `None`.

### Bare `@iterative_migration` without parentheses raises `MigrationDefinitionError`

Who hits it: migration classes decorated with `@iterative_migration` without parentheses, or passing a non-sequence / non-`Document` value to `document_models`.

Old (2.2.0):

```python
@iterative_migration  # silently succeeded as a no-op and marked the migration applied
async def migrate(self, input_document: OldDoc, output_document: NewDoc):
    output_document.title = input_document.name
```

New (3.0):

```python
@iterative_migration()  # bare @iterative_migration without parentheses (or invalid document_models)
# now raises MigrationDefinitionError at decoration time with a hint
async def migrate(self, input_document: OldDoc, output_document: NewDoc):
    output_document.title = input_document.name
```

What to do: write `@iterative_migration()` with parentheses (or pass a sequence of `Document` classes to `document_models`).

### `User.password_hash` and `Token.secret_hash` are `Sensitive[str]`

Who hits it: code using `beanie.auth` that reads `User.password_hash` or `Token.secret_hash` directly as a plain `str` or expects hashes in `model_dump_json()`.

Old (3.0 pre-release):

```python
raw_hash: str | None = user.password_hash
token_hash: str = token.secret_hash
```

New (3.0):

```python
# beanie.auth.User.password_hash is Sensitive[str] | None = None
# beanie.auth.Token.secret_hash is Sensitive[str]
# repr(), str(), model_dump_json(), and FastAPI response_model emit "[redacted]" / Sensitive('[redacted]').
raw_hash = (
    user.password_hash.reveal() if user.password_hash is not None else None
)
token_hash = token.secret_hash.reveal()
```

What to do: call `.reveal()` where code intentionally reads the raw hash string.

### `auth.can(..., None)` and `acan(..., None)` fail closed when an object rule exists

Who hits it: `beanie.auth` callers that pass an explicit `None` as the third `obj` argument to `auth.can(subject, right, None)`, `await auth.acan(subject, right, None)`, or `await starlette.acan(request, right, None)` when an object rule is registered for `right`.

Old (3.0 pre-release):

```python
auth.can(
    user, Right.EDIT, None
)  # silently returned True when role allowed the right
await auth.acan(user, Right.EDIT, None)  # silently returned True
```

New (3.0):

```python
auth.can(
    user, Right.EDIT, None
)  # raises UsageError with a hint when an object rule exists
auth.can(
    user, Right.EDIT
)  # omitting obj still performs the role-only check
```

What to do: pass the actual target object when checking an object-scoped right, or omit the `obj` argument for a role-only check.

### Child `Document.Settings` inherits safety flags from ancestor `Settings`

Who hits it: a `Document` subclass that declares its own `class Settings:` (for example to set `name` or `indexes`) under an ancestor `Document` that enables `use_soft_delete`, `use_revision`, `use_state_management`, or `validate_on_save`.

Old (2.2.0):

```python
class Base(Document):
    class Settings:
        use_soft_delete = True

class Child(Base):
    class Settings:
        name = "children"   # silently reset use_soft_delete to False
```

New (3.0):

```python
class Child(Base):
    class Settings:
        name = "children"  # inherits use_soft_delete, use_revision, use_state_management,
        # and validate_on_save from ancestor Settings (nearer ancestor wins per key)
        # unless explicitly overridden on Child.Settings
```

What to do: set a safety flag explicitly to `False` on the child `Settings` only if the child should opt out of its ancestor's setting.

### validate_self takes named arguments only

Who hits it: code that calls `doc.validate_self(...)` with a positional argument or a keyword other than `skip_actions` and `skip_actions_on`.

Old (2.2.0):

```python
doc.validate_self(session)      # the argument was dropped without a word
doc.validate_self(session=s)    # the keyword was dropped too
```

New (3.0):

```python
doc.validate_self(session)  # TypeError
doc.validate_self(session=s)  # TypeError
doc.validate_self(
    skip_actions=None, skip_actions_on=None
)  # works as before
```

What to do: remove every argument except `skip_actions` and `skip_actions_on`.

### Operators cannot be changed after creation

Who hits it: code that sets an attribute on an operator such as `Eq` or `Set` after it was built, or that deep-copies an operator.

Old (2.2.0):

```python
e = Eq("a", 1); e.other = 2                    # worked, next query {'a': 2}
s = Set({"p": 1}); s.expression = {"x": 1}     # worked: {'$set': {'x': 1}}
type(copy.deepcopy(And({"a": 1}, {"b": 2})))   # dict, not And
```

New (3.0):

```python
e.other = 2  # UsageError "operators cannot be changed after creation: Eq has no settable 'other'"
# hint: "Build a new operator with the value you want."
copy.deepcopy(op)  # an operator of the same type, same query
```

What to do: build a new operator, for example `Eq(P.a, 2)`.

### Text and iterative_migration settings go by name only

Who hits it: code that passes the settings of `Text(...)` or `@iterative_migration(...)` by position.

Old (2.2.0):

```python
Text("run", "english", True)
@iterative_migration([Doc], 500)
```

New (3.0):

```python
Text("run", language="english", case_sensitive=True)
@iterative_migration([Doc], batch_size=500)   # the list of models stays positional
# the old positional calls: TypeError
```

What to do: write the settings by name.

### Settings of find_all, count, aggregate, avg, max, min, sum, fetch_link, update queries and delete go by name only

Who hits it: code that passes `session`, `ignore_cache` or other settings by position to a find, count, aggregate or update query, or to a delete.

Old (2.2.0):

```python
Product.avg(Product.price, session, True)
Product.find_all(0, 10, None, None, session)
query.inc({...}, session)
query.delete(session)
```

New (3.0):

```python
# the calls above raise TypeError
Product.avg(Product.price, session=session, ignore_cache=True)
Product.find_all(skip=0, limit=10, session=session)
```

What to do: pass `session`, `ignore_cache` and the other settings by name; field, expression, pipeline and projection model stay positional.

### Settings of bulk_writer, BulkWriter and AggregationQuery go by name only

Who hits it: code that passes `session` or `ordered` by position.

Old (2.2.0):

```python
Product.bulk_writer(session)
BulkWriter(session)
BulkWriter(None, False)
```

New (3.0):

```python
# the calls above raise TypeError
BulkWriter(session=session, ordered=False)
```

The session belongs to the writer, `BulkWriter(session=session)`; passing `session=` to a write method alongside `bulk_writer=writer` raises `NotSupportedError` (`BulkWriter.add_operation()` is now private as `_add_operation()`).

What to do: write the settings by name; model, operation, pipeline, find query and projection model stay positional.

### Settings of Link.fetch and the FindOne and FindMany verbs go by name only

Who hits it: code that passes `fetch_links` or `session` by position to `Link.fetch`, `delete_many` and similar calls.

Old (2.2.0):

```python
link.fetch(True)
query.delete_many(session)
```

New (3.0):

```python
# the calls above raise TypeError
link.fetch(fetch_links=True)
query.delete_many(session=session)
```

What to do: write the settings by name (`Link.fetch_one(link, session=session)` too); the link, the links, the replacing document, the pipeline and the projection model stay positional.

### Settings of Document.get, set, inc, current_date, sync and inspect_collection go by name only

Who hits it: code that passes `session` or `ignore_cache` by position to these calls.

Old (2.2.0):

```python
Product.get(id, session)
Product.get(id, None, True)
doc.inc({...}, session)
```

New (3.0):

```python
# the calls above raise TypeError
Product.get(id, session=session, ignore_cache=True)
```

What to do: write the settings by name; the id and the expression stay positional (`sync` keeps `merge_strategy` positional).

### Settings of create, insert_one, insert_many, replace_many and delete_all go by name only

Who hits it: code that passes `session` or `bulk_writer` by position to these calls.

Old (2.2.0):

```python
Product.insert_many(items, session)
Product.delete_all(session)
```

New (3.0):

```python
# the calls above raise TypeError
Product.insert_many(items, session=session)
Product.delete_all(session=session)
```

What to do: write `session=`, `bulk_writer=` and `link_rule=` by name; the data (document, documents) stays positional.

### A BackLink whose original_field is not a Link field of the target is an InitError

Who hits it: a `BackLink` whose `original_field` names something that is not a `Link` field of the target class.

Old (2.2.0):

```python
# init passed, and the back link was empty at read time
```

New (3.0):

```python
# init_beanie raises InitError
# the message names the owner class and field, the wrong name and the target class;
# the hint lists the Link fields of the target
# original_field may be the Python name or the alias (stored key) of the Link field
```

What to do: fix `original_field` so that it names a `Link` field of the target.

### Settings of Document.save go by name only

Who hits it: code that passes `session` or `link_rule` to `save()` by position.

Old (2.2.0):

```python
doc.save(session)  # the first positional argument was the session
doc.save(None, WriteRules.WRITE)
```

New (3.0):

```python
# the calls above raise TypeError
doc.save(session=session)
doc.save(link_rule=WriteRules.WRITE)
```

What to do: write the settings by name.

### Write calls return WriterResult, not the pymongo result types

Who hits it: code that checks or uses `InsertManyResult`, `UpdateResult` or `DeleteResult` from a write call, or that uses the `None` result of a soft delete.

Old (2.2.0):

```python
# insert_many gave InsertManyResult
# find(...).update(), update_all(), replace_one() gave UpdateResult
# find(...).upsert(..., on_insert=doc) gave the inserted Document on insert
# find(...).delete(), delete_all(), document.delete() gave DeleteResult
# delete() of a document of a soft delete class gave None
```

New (3.0):

```python
from beanie.bulk import WriterResult

# one WriterResult for all writes: acknowledged, inserted_count, inserted_ids,
#   matched_count, modified_count, deleted_count, upserted_count, upserted_id, raw_result
# upsert(..., on_insert=doc) also returns WriterResult (upserted_id=doc.id, upserted_count=1)
# a count with no meaning for the call is None; result.raw is the driver result
isinstance(result, UpdateResult)  # False now
```

What to do: read the counts as before; replace isinstance checks of driver types with checks of the fields or of `result.raw`.

### Stored keys of the revision and the soft delete mark get an underscore

Who hits it: code that reads or queries the stored keys `revision_id` and `deleted_at`, that gives them an own alias, or that reads old data. **Silent** (old rows keep the old keys, so soft deleted documents look alive and revision protection is off; a 3.0 `save()` or `replace()` on a 2.x soft-deleted row without `v2_compatibility=True` permanently erases the 2.x `deleted_at` mark so `beanie compat upgrade` can no longer restore it, and a 3.0 soft delete creates a conflict row with both keys)

Old (2.2.0):

```python
# a saved row: {"_id": ..., "revision_id": ...}, and deleted_at on soft delete
Note(text="a").model_dump(
    by_alias=True
)  # {"_id": None, "text": "a", "deleted_at": None}


class M(Document):
    revision_id: UUID | None = Field(None, alias="rev")  # worked


Note.find(
    {"deleted_at": None}
)  # the raw key and the attribute had the same name
```

New (3.0):

```python
# a row: {"_id": ..., "_revision_id": ..., "_deleted_at": None}
# the values are read as note.beanie_state.deleted_at and note.beanie_state.revision_id; note.deleted_at and doc.revision_id are gone, the names are free for your own fields
Note(text="a").model_dump(
    by_alias=True
)  # {"_id": None, "text": "a"}   (the mark is not in the dump; the stored row has _deleted_at)
# a field or alias stored as "_revision_id" or "_deleted_at", or a field named beanie_revision_id or beanie_deleted_at: InitError from init_beanie; the hint says to rename it or set Settings.revision_key / Settings.deleted_key
# an own field revision_id or deleted_at with its own alias is fine now
init_beanie(
    ..., v2_compatibility=True
)  # keeps the 2.x names for all classes
```

What to do: enable `v2_compatibility=True` or run `beanie compat upgrade` before the first 3.0 writer starts (otherwise `save()` / `replace()` permanently drops the 2.x `deleted_at` mark), and write the new key names in raw queries.

### delete_all and replace_one are lazy

Who hits it: code that passes `delete_all()` or `find_one(...).replace_one(...)` to `asyncio.create_task`, or that tests it with `inspect.iscoroutinefunction`.

Old (2.2.0):

```python
asyncio.create_task(Product.delete_all())          # worked
inspect.iscoroutinefunction(Product.delete_all)    # True
```

New (3.0):

```python
await Product.delete_all()  # same result
q = (
    Product.delete_all()
)  # a DeleteMany object, nothing is sent until awaited
asyncio.create_task(
    Product.delete_all()
)  # TypeError (a DeleteMany is awaitable, not a coroutine)
asyncio.ensure_future(Product.delete_all())  # works
```

What to do: use `ensure_future` or `gather`, or wrap the call in a small async function. A write query that is built and never awaited gives a RuntimeWarning.

### BackLink[Child] lists only its own class and its children

Who hits it: code with `BackLink[Dog]` where the linking documents are of several classes of one family.

Old (2.2.0):

```python
class Pet(Document): owner: Link[Owner]
class Dog(Pet): ...
class Cat(Pet): ...
class Owner(Document): dogs: list[BackLink[Dog]]   # original_field "owner"
owner = await Owner.get(id, fetch_links=True)
[p.name for p in owner.dogs]   # ["rex", "tom"]   tom is a Cat
```

New (3.0):

```python
[p.name for p in owner.dogs]  # ["rex"]
# BackLink[Pet] (the root) still lists the whole family; a forward Link is not changed
```

What to do: type the back link with the class you want to list, for example `BackLink[Pet]`.

### Soft delete delete() writes only the deleted mark

Who hits it: code that changes a soft delete document in memory and then calls `delete()`.

Old (2.2.0):

```python
# delete() set deleted_at (stored as _deleted_at in 3.0) and saved the WHOLE document;
# it ignored session, bulk_writer, link_rule and skip_actions;
# a stale object overwrote the row; a gone row was inserted again
```

New (3.0):

```python
note = await Note.get(i)
note.n = 5  # not saved
await (
    note.delete()
)  # writes only {"$set": {"_deleted_at": ...}}; the row keeps its old n
# a row that is gone returns WriterResult(deleted_count=0); a revision model gets a new revision, the revision of the copy is not checked
```

What to do: call `await doc.save()` before `delete()` to keep an unsaved change, or read the document again. On a soft-delete model with `use_revision=True`, calling `delete()` on a stale copy no longer raises `RevisionIdWasChanged` (2.2.0 ran a full `save()` and refused stale copies); the copy's revision is not checked, a new revision is written, and a row that is already gone returns `WriterResult(deleted_count=0)`.

### A changed view stops init_beanie

Who hits it: an application with a `View` whose stored source or pipeline differs from the class declaration and that calls `init_beanie()` with default arguments.

Old (2.2.0):

```python
await init_beanie(database=db, document_models=[Item, ItemView])
# passed silently and kept serving the old stored view; recreate_views=True rebuilt every view at every start
```

New (3.0):

```python
await init_beanie(database=db, document_models=[Item, ItemView])
# raises ViewChangedError (StateError) naming the view and what differs

await init_beanie(
    database=db,
    document_models=[Item, ItemView],
    on_view_change=ViewChange.RECREATE,
)
# or on_view_change=ViewChange.WARN to log a warning and keep running with the old stored view
```

What to do: pass `on_view_change=ViewChange.RECREATE` to rebuild changed views on start, or `on_view_change=ViewChange.WARN` to keep the existing view while migrating. See [Views](../odm/views.md).

### update(), set() and inc() of a document are plain commands

Who hits it: code that relied on Update actions to change the object and add to the update, or that uses the conflict settings of actions (`action_conflict_resolution`).

Old (2.2.0):

```python
# Update actions could change the object and what they changed was added to the update
# save() and save_changes() ran the Update actions
# class setting action_conflict_resolution, ActionConflictResolution
```

New (3.0):

```python
# exactly what you pass is written; Update actions run only for side effects
# save() and save_changes() run Save and SaveChanges actions, not Update actions
# removed: the class setting action_conflict_resolution and ActionConflictResolution
# on_conflict passed to update(): UsageError; an update operator whose body is not a mapping: UpdateError
```

What to do: move a field that must always be written into a Save and SaveChanges action.

### A write on a bulk writer finishes at the commit

Who hits it: code that reads the saved state, `revision_id` or after actions of a document written through a bulk writer before `commit()`.

Old (2.2.0):

```python
# with a bulk_writer the saved state, file work, new revision id and after actions
# ran at the call, so a failed commit had changed the object already
```

New (3.0):

```python
# before actions run at the call
# saved state, file work, new revision id and after actions run when the database has applied the operation,
#   once per operation, in queue order
# a failed commit leaves the unapplied operations in the writer; a second commit() does their work once
```

What to do: read results after `commit()`. See docs/odm/actions.md.

### Soft delete changes: with_deleted, hard and find_many_in_all

Who hits it: code on a soft delete model that uses `find_many_in_all()`, or that expects `find(...).delete()` and `delete_all()` to remove rows.

Old (2.2.0):

```python
Note.find_many_in_all()
Note.find(
    ...
).delete()  # removed the live rows for real; only doc.delete() was soft
Note.delete_all()  # removed the live rows for real
```

New (3.0):

```python
Note.find_many(with_deleted=True)  # find_many_in_all() is removed
Note.find(...).delete()  # sets the deleted mark instead of removing rows
Note.find(...).delete(hard=True)  # remove live rows for real
Note.find(..., with_deleted=True).delete(
    hard=True
)  # also the soft deleted ones
# delete_all() takes with_deleted and hard; update_all() takes with_deleted
# hard=True or with_deleted=True on a model without soft delete: no error, they change nothing
```

What to do: replace `find_many_in_all()` with `find_many(with_deleted=True)`; use `hard=True` for real removal. `with_deleted` is only for finding.

### MongoDB 6.0 is the oldest supported server

Who hits it: a deployment on MongoDB 5.0 or older.

Old (2.2.0):

```python
# MongoDB 5.0 supported
await init_beanie(...)
```

New (3.0):

```python
await init_beanie(
    ...
)  # MongoDBVersionError: "Beanie 3 needs MongoDB 6.0 or newer, the server is 5.0.21"
# add_database() raises it too; fast_start=True makes no server calls and does not check
```

What to do: upgrade the server to MongoDB 6.0 or newer.

### A stored row that does not fit the model raises StoredDataError

Who hits it: code that catches `pydantic.ValidationError` around a read of stored data.

Old (2.2.0):

```python
try:
    items = await Product.find(...).to_list()
except pydantic.ValidationError:      # caught a bad stored row
    ...
```

New (3.0):

```python
try:
    items = await Product.find(...).to_list()
except (
    StoredDataError
) as error:  # error.collection, error.document_id, error.field
    ...
# the message names collection, _id, model and field paths, no field values; the pydantic error is the cause
```

What to do: change the `except`; `Product(price="abc")` still raises `pydantic.ValidationError`.

### Update and delete with sort, skip or limit run in two steps

Who hits it: code that calls `update()`, `delete()` or `upsert()` on a query with `sort`, `skip` or `limit`. **Silent**

Old (2.2.0):

```python
await (
    Note.find(Note.status == "new")
    .skip(100)
    .limit(10)
    .update(Set({Note.status: "old"}))
)
# every note with status "new" became "old"; sort, skip and limit were ignored
```

New (3.0):

```python
# only the 10 notes after the first 100 (in sort order) change; two commands, not atomic:
# step 1 reads the ids with filter, sort, skip and limit
# step 2 writes by {"$and": [filter, {"_id": {"$in": ids}}]}
# a write with a bulk_writer and one of these options is refused with a QueryError that says why
```

What to do: check code that relied on sort, skip or limit being ignored. See docs/odm/atomicity.md.

### A query is immutable, a step returns a new query

Who hits it: code that calls `query.limit(5)`, `query.sort(...)` or similar and drops the result. **Silent**

Old (2.2.0):

```python
query = Product.find()
query.limit(5)                 # the query is limited to 5
rows = await query.to_list()   # at most 5 rows
```

New (3.0):

```python
query = Product.find()
query.limit(5)  # does nothing: the result is dropped, no error
rows = await query.to_list()  # all rows
query = query.limit(5)  # keep the result
```

The method `query.clone()` is gone: `clone()` is removed (use `copy.copy(query)`). The update expressions of an update query are a `tuple` (they were a list). `find(...).update(..., session=s)` no longer sets the session of the `find` query.

What to do: search for bare lines like `query.sort(...)`, `query.limit(...)`, `query.find(...)`, `query.set_session(...)` and assign or chain the result.

### Aggregation copies the pipeline it is given

Who hits it: code that changes a stage inside the pipeline after it called `aggregate(pipeline)`. **Silent**

Old (2.2.0):

```python
pipeline = [{"$match": {"n": 1}}]
query = Item.aggregate(pipeline)
pipeline[0]["$match"]["n"] = (
    2  # the query matched n == 2 (the stage dict was shared; appending to the list did not reach the query)
)
```

New (3.0):

```python
# the query holds a deep copy made at the call; later changes of pipeline do nothing
```

What to do: build the final pipeline before the call, or call `aggregate()` again after the change.

### A stale replace in a BulkWriter raises RevisionConflictError at commit

Who hits it: code that replaces a document of a revision model through a `BulkWriter` and checks `matched_count` after `commit()`.

Old (2.2.0):

```python
w = BulkWriter()
await part.replace(bulk_writer=w)
result = (
    await w.commit()
)  # no error; result.matched_count == 0, the write was lost
```

New (3.0):

```python
w = BulkWriter()
await part.replace(bulk_writer=w)
await w.commit()  # raises RevisionConflictError
# applied operations stay applied; in a transaction all roll back; same for a linked document in a cascade
```

What to do: catch `RevisionConflictError` instead of checking `result.matched_count`.

### Indexed() on the item type of a list makes a multikey index

Who hits it: code with `list[Annotated[str, Indexed()]]` or `Optional[list[Annotated[...]]]`; a unique mark on the item can make init fail.

Old (2.2.0):

```python
class Post(Document):
    tags: list[Annotated[str, Indexed()]]   # NO index, no error
    # Indexed(unique=True) on the item: no index, duplicates accepted
```

New (3.0):

```python
# index tags_1 (multikey); with unique=True a unique multikey index
# init_beanie fails with DuplicateKeyDriverError if the collection already holds duplicates of that field
# Annotated[list[str], Indexed()] is unchanged
```

What to do: clean duplicates before `init_beanie` when you use a unique mark on an item type.

### fetch_all_links reads the database, not the cache

Who hits it: code that calls `fetch_all_links()` and relied on a cached linked document.

Old (2.2.0):

```python
await (
    doc.fetch_all_links()
)  # could answer from the model cache (an old linked document)
# lost with_deleted for a document without an id
```

New (3.0):

```python
await doc.fetch_all_links()  # always reads the database (ignore_cache) and passes with_deleted to every link field
```

What to do: nothing, unless you relied on the cache.

### A failed step of a queued write or a cascade no longer hides the other steps

Who hits it: code that commits a `BulkWriter` or saves a cascade where one step (for example a file store delete) fails.

Old (2.2.0):

```python
await doc.replace(bulk_writer=w)
await w.commit()  # the file store fails on delete
# the first error stopped the rest: revision_id in memory stayed old while the row had the new one,
# so the next save() raised RevisionIdWasChanged (the 2.x name of RevisionConflictError); after hooks were skipped; cascade siblings were cancelled
```

New (3.0):

```python
# a queued write records the baseline and revision first, then does every step
# a cascade without a session and fetch_all_links finish all siblings
# doc.beanie_state.revision_id equals the row; the first error is still raised, other errors are added as notes
```

What to do: nothing, unless you worked around the old state.

### Soft delete runs the Delete hook, not Save and Update

Who hits it: code with hooks on a model that uses soft delete. **Silent**

Old (2.2.0):

```python
# a soft delete ran the hooks of Save and Update
@before_event(Save, Update)
def log_change(self): ...
```

New (3.0):

```python
# a soft delete runs the hooks of Delete
@before_event(Delete)
def log_change(self): ...
```

What to do: move the hooks you need during a soft delete to Delete events.

### insert_many and insert_one with a writer run the Insert hooks

Who hits it: code with Insert hooks that calls insert_many, or insert_one with a bulk writer. **Silent**

Old (2.2.0):

```python
await Product.insert_many(items)           # no Insert hook ran
await Product.insert_one(p, bulk_writer=w) # no Insert hook ran
```

New (3.0):

```python
await Product.insert_many(items)  # Insert hooks run once per object
await Product.insert_one(p, bulk_writer=w)  # Insert hooks run
```

What to do: check that your Insert hooks are safe to run in these calls.

### distinct takes session by name

Who hits it: code that passes a session as the third argument of distinct.

Old (2.2.0):

```python
await Person.distinct("city", {"age": 30}, session)
```

New (3.0):

```python
await Person.distinct("city", {"age": 30}, session=s)
# a positional session: TypeError. FindMany.distinct(key, session=s) works the same way
```

What to do: write session= by name.

### replace, save_changes and delete take settings by name only

Who hits it: code that passes session or a flag by position to replace, save_changes or delete. **Silent** (in 2.2.0 a session given to replace went into ignore_revision)

Old (2.2.0):

```python
await doc.replace(
    session
)  # session went into ignore_revision: no session, revision check off
await doc.delete(session)
await doc.save_changes(True)
```

New (3.0):

```python
await doc.replace(
    session
)  # TypeError: Document.replace() takes 1 positional argument but 2 were given
await doc.replace(session=session)
await doc.delete(session=session)
await doc.save_changes(ignore_revision=True)
```

What to do: name every setting, also for save(): doc.save(session=session).

### init_beanie takes the models second and every flag by name

Who hits it: code that calls init_beanie with a connection string or a flag by position.

Old (2.2.0):

```python
await init_beanie(db, None, [Note], True)   # True was allow_index_dropping
await init_beanie(None, "mongodb://localhost/shop", [Note])
```

New (3.0):

```python
await init_beanie(
    db, None, [Note], True
)  # TypeError: init_beanie() takes from 0 to 2 positional arguments but 4 were given
await init_beanie(db, [Note], allow_index_dropping=True)
await init_beanie(
    connection_string="mongodb://localhost/shop", document_models=[Note]
)
```

What to do: pass models second, and connection_string and every flag by name. A connection string in the models place gives InitError.

### A class key (_class_id) in the filter no longer switches the class rule off

Who hits it: code that writes _class_id in a find filter to read rows of another class. **Silent**

Old (2.2.0):

```python
await Kid.find({"_class_id": "Par"}).to_list()  # a Par row read as Kid
await Par.find(
    {"_class_id": "Par.Kid"}
).to_list()  # [Kid(n=2, k=5)]: children without with_children
```

New (3.0):

```python
await Kid.find({"_class_id": "Par"}).to_list()  # []
await Par.find({"_class_id": "Par.Kid"}).to_list()  # []
await Par.find(
    {"_class_id": "Par.Kid"}, with_children=True
).to_list()  # [Kid(n=2, k=5)]
```

What to do: query the class you want, or use with_children=True on the parent.

### A write by query changes the revision of a use_revision model

Who hits it: code that updates a use_revision model by query and later saves an older copy. **Silent**

Old (2.2.0):

```python
stale = await Account.get(id)
await Account.find(Account.owner == "Ann").update(Set({Account.balance: 7}))
await stale.save()  # wrote the old balance over 7; a $set of revision_id by hand was accepted
```

New (3.0):

```python
# every write by query gives the changed rows a new revision_id
await stale.save()   # RevisionConflictError
# an update that writes the _revision_id key: UpdateError with a hint
```

What to do: reload the document after a query update before you save it; never write revision_id by hand.

### A cascade write no longer calls an overridden save(), insert() or replace()

Who hits it: code that overrides save, insert, replace, delete or restore on a linked document and relies on a cascade calling it. **Silent**

Old (2.2.0):

```python
class Child(Document):
    async def save(self, *a, **kw):
        audit(self)
        return await super().save(*a, **kw)


await Parent(child=Child()).save(
    link_rule=WriteRules.WRITE
)  # audit(child) ran
```

New (3.0):

```python
# audit(child) does not run in the cascade; a direct await child.save() still calls the override
class Child(Document):
    @before_event(Insert, Save)
    def audit_it(self):
        audit(self)  # hooks run for linked documents, once each
```

A new linked document runs the Insert hooks and an existing one runs the Save hooks, so name both events when the audit must see every linked document.

What to do: move the override code into a hook.

### A DBRef with another database or a Link of a wrong class is refused; Link equality changes

Who hits it: code that builds a DBRef with a database name, or a Link of the wrong class, or compares or hashes links.

Old (2.2.0):

```python
# 1. DBRef("coll", id, "otherdb") was accepted and the database name kept
# 2. a ready Link of the parent class was accepted in a Link[Child] field
# 3. two links to one id were not equal (== and hash by identity)
```

New (3.0):

```python
# 1. pydantic.ValidationError (text: Reference ... names the database ...); leave the database out of the reference
# 2. pydantic.ValidationError (text: A Link to Pet cannot stand in for a Link[Owner]); a Link of a subclass is still allowed
# 3. links are equal when class and id are the same (a set or dict now holds one entry)
```

What to do: drop the third part of the DBRef, and build the link with the target class.

### A condition on a linked document without fetch_links raises

Who hits it: code that filters on a field of a linked document without fetch_links. **Silent**

Old (2.2.0):

```python
await Order.find(Order.customer.city == "Oslo").to_list()   # silently []
```

New (3.0):

```python
await Order.find(
    Order.customer.city == "Oslo"
).to_list()  # QueryError: ... Add fetch_links=True
await Order.find(
    Order.customer.city == "Oslo", fetch_links=True
).to_list()  # the matching orders
```

What to do: add fetch_links=True; find_one and count raise the same error.

### A missing migration folder stops the command

Who hits it: a `beanie migrate` call with a path that does not exist.

Old (2.2.0):

```sh
beanie migrate -uri "$URI" -db shop -p nope --no-use-transaction   # prints nothing, exit 0
```

New (3.0):

```sh
beanie migrations run --connection-string "$URI" --database shop --out nope --no-use-transaction
# (beanie migrate and the options -uri, -db and -p still work but are deprecated)
# exit 1
# Error: The migration folder nope does not exist. Create it (`beanie migrations new --create` makes it) or check the path given with --out.
```

What to do: create the folder first or give the right path. The error class in code is MigrationFolderNotFoundError.

### DBHandler and the helper modules of the runner are gone

Who hits it: a migration file that imports DBHandler or a helper module of beanie.migrations.

Old (2.2.0):

```python
from beanie.migrations.database import DBHandler
class Forward:
    @free_fall_migration(document_models=[OldNote])
    async def go(self, session):
        await DBHandler.get_db()["x"].insert_one({"a": 1}, session=session)
```

New (3.0):

```python
# exit 1: Error: The migration file 20260101000000_m.py cannot be loaded because of
# ModuleNotFoundError: No module named 'beanie.migrations.database'.
await session.client["shop"]["x"].insert_one({"a": 1}, session=session)
```

What to do: take the database from the session, or write through a Document class in document_models; import iterative_migration and free_fall_migration from beanie.migrations.

### Typos in a migration file are errors

Who hits it: a migration file with a misspelled class, an undecorated async function or an unknown output field. **Silent** (in 2.2.0 the file ran, was logged as applied and changed nothing)

Old (2.2.0):

```python
class Foward:  # instead of Forward: applied, empty
    ...


output_document.titel = (
    "x"  # a name the output model has no field for: applied, value lost
)
```

New (3.0):

```python
# exit 1, nothing written, not logged
# Error: The migration file 20260101000000_m.py has no class Forward, but it has a class Foward: did you mean Forward? ...
# Error: the migration function go sets titel on output_document, but OldNote has no such field. ...
```

What to do: fix the name; an async function in Forward also needs @iterative_migration() or @free_fall_migration().

### Environment variables and settings of the migration runner

Who hits it: runs of beanie migrate that read BEANIE_* variables or pyproject.toml.

Old (2.2.0):

```python
# BEANIE_ALLOW_INDEX_DROPPING=false or 0 gave allow_drop True
# a missing connection string became the text 'None'; use_transaction was False without an argument
# a file that could not be loaded gave a raw traceback; backward through a file without Backward moved the log, exit 0
```

New (3.0):

```python
# true, false, 1, 0, yes, no, on, off in any case; other text gives MigrationSettingsError; a given value wins over the variable
# use_transaction defaults to True; a file that cannot be loaded gives MigrationError naming the file
# backward through a file without Backward gives MigrationError
```

What to do: check your BEANIE_* variables and the use_transaction default.

## B. Removed, renamed and deprecated

A removed name raises an error that says what to use. A renamed or deprecated name still works and warns. The entry says so.

### ActionConflictResolution and Settings.action_conflict_resolution

Who hits it: code that imports `ActionConflictResolution` or sets `action_conflict_resolution` in a class Settings. **Silent** (a hook change is no longer merged into the update)

Old (2.2.0):

```python
from beanie import ActionConflictResolution


class Product(Document):
    price: int = 0
    stamp: int = 0

    class Settings:
        action_conflict_resolution = (
            ActionConflictResolution.UPDATE_WINS
        )  # the default

    @before_event(Update)
    def touch(self):
        self.stamp += 1


await product.update(Set({Product.price: 5}))
# the hook change (stamp) was merged into the update and written
```

New (3.0):

```python
from beanie import (
    ActionConflictResolution,
)  # RemovedNameError (an ImportError)

await product.update(
    Set({Product.price: 5})
)  # only price=5 is written; the hook change is not
await product.update(
    Set({Product.price: 5}), on_conflict="raise"
)  # UsageError: on_conflict is not an option any more
```

What to do: remove the action_conflict_resolution setting and every ActionConflictResolution import; a field that must always be written is set by a Save or SaveChanges action. See [Actions and update()](../odm/update.md#actions-and-update-side-effects-only).

### Removed Settings keys union_doc_alias, lazy_parsing and action_conflict_resolution; lazy_parse

Who hits it: a class Settings that sets one of these three keys, or code that reads with `lazy_parse=True` or uses the `LazyModel` base class.

Old (2.2.0):

```python
class Settings:
    lazy_parsing = True   # also union_doc_alias, action_conflict_resolution

Model.find(..., lazy_parse=True)
```

New (3.0):

```python
# init_beanie raises ModelError:
# "Gone.Settings has attributes Beanie does not know: 'lazy_parsing' was removed in Beanie 3.0: ..."
# a misspelled key gives the same error without the "was removed" text
Model.find(
    ..., lazy_parse=True
)  # QueryError (a TypeError) that points to projections
Model.find(..., projection_model=Small)  # read only some fields
# from beanie import LazyModel: ImportError
```

What to do: for `lazy_parsing` and `lazy_parse` use `projection_model` (see the page "Reading large documents"); for `union_doc_alias` set `Settings.class_value` to the old alias under a root with `Settings.is_root = True`; delete `action_conflict_resolution`. To keep attributes of your own in `Settings`, call `init_beanie(..., strict_settings=False)`.

### UnionDoc and Settings.union_doc

Who hits it: code that groups several document classes in one collection with `UnionDoc` (removed in 3.0).

Old (2.2.0):

```python
class Shapes(UnionDoc):
    class Settings:
        name = "shapes"

class Circle(Document):
    class Settings:
        name = "circle"
        union_doc = Shapes

await Shapes.find().to_list()      # every member
```

New (3.0):

```python
# from beanie import UnionDoc gives RemovedNameError, no warning period;
# so does UnionDoc read from the module beanie.odm.union_doc
class Shapes(Document):
    class Settings:
        name = "shapes"
        is_root = True

class Circle(Shapes):
    class Settings:
        class_value = "circle"     # the old alias

await Shapes.find(with_children=True).to_list()   # every member
await Circle.find().to_list()                      # Circle rows only
```

What to do: set class_value to the old alias (the old Settings.name of the member, or its class name); without it Circle.find() returns nothing, and the member Settings.name is ignored. init_beanie warns (UserWarning) when the collection holds rows stored under the plain class name of a member that has no class_value. Keep the root class empty and make only the members: see [Keep the root empty](../odm/multi-model.md#keep-the-root-empty) in the multi-model page.

### Servers older than MongoDB 5, AWS and Azure DocumentDB

Who hits it: a deployment on a server older than 5, or on DocumentDB.

Old (2.2.0):

```python
# fetch_links with nested links on a server reporting version 4 built a correlated $lookup sub-pipeline
# the check that time series collections need MongoDB 5 existed
```

New (3.0):

```python
# init_beanie raises MongoDBVersionError on any server older than 6.0
#   ("Beanie 3 needs MongoDB 6.0 or newer, the server is 4.4.9"), so the 4 and 5 paths are gone:
#   nested links always build the localField/foreignField $lookup, and the separate time series check is part of the same version check
```

What to do: run MongoDB 6.0 or newer (see "init_beanie fails on a MongoDB server older than 6.0"); AWS and Azure DocumentDB are not tested.

### Private attributes _class_id, _children, _cache, _link_fields and _has_soft_delete

Who hits it: code that reads these private class attributes.

Old (2.2.0):

```python
Car._class_id        # "Vehicle.Car"
Vehicle._children    # {"Vehicle.Car": Car}
Note._cache          # None before init, the LRU cache after init
```

New (3.0):

```python
Car._class_id        # AttributeError
Vehicle._children    # AttributeError
Note._cache          # AttributeError (not None)
```

What to do: use the stored _class_id key, `Model.find(with_children=True)`, and `Model.beanie_model.settings.use_cache` or `Model.beanie_model.settings.use_soft_delete`.

### DocumentWithSoftDelete and find_many_in_all

Who hits it: a class that takes soft delete from the base class DocumentWithSoftDelete, or code that reads live and deleted rows with `find_many_in_all`.

Old (2.2.0):

```python
from beanie import DocumentWithSoftDelete
class Shape(DocumentWithSoftDelete): ...
await Shape.find_many_in_all().to_list()   # live and deleted rows
```

New (3.0):

```python
# from beanie import DocumentWithSoftDelete: RemovedNameError (an ImportError), "was removed in Beanie 3.0", with the edit
class Shape(Document):
    class Settings:
        use_soft_delete = True


await doc.delete(hard=True)  # deletes for good
await Shape.find_many(with_deleted=True).to_list()  # live and deleted rows
Shape.find_many_in_all  # AttributeError
```

What to do: derive from Document and set `Settings.use_soft_delete = True`; use `find_many(with_deleted=True)` instead of `find_many_in_all`.

### Internal modules of Beanie 2

Who hits it: code that imports `Where` or anything from beanie.odm.utils, beanie.odm.interfaces, beanie.odm.operators, beanie.odm.settings, other beanie.odm internals or beanie.migrations internals.

Old (2.2.0):

```python
from beanie.odm.utils.dump import get_dict
# also get_field_type, get_model_dump, convert_ids, Encoder, extract_id_class,
# SetRevisionId, Where, UnionDocSettings (all from other beanie.odm modules), and MigrationNode from beanie.migrations.runner
```

New (3.0):

```python
from beanie.odm.utils.dump import get_dict
# ModuleNotFoundError: No module named 'beanie.odm.utils.dump'
# ImportError where a shim module remains, e.g. SetRevisionId from beanie.odm.operators.update.general
```

What to do: remove the import; there is no shim and no replacement. The table "Internal names of Beanie 2 that are gone" lower on this page lists the gone names. `Where` has no replacement.

### RunningDirections and iterative_migration options

Who hits it: migration code that imports RunningDirections or passes options to iterative_migration.

Old (2.2.0):

```python
from beanie.migrations.models import RunningDirections
@iterative_migration(None, 5)    # batch_size by position was allowed
```

New (3.0):

```python
from beanie.migrations import RunningDirections
# the module beanie.migrations.models is gone
# iterative_migration(document_models=None, *, batch_size=10000, run_actions=True)
# batch_size is keyword-only now; run_actions is new in 3.0, also keyword-only
```

What to do: import RunningDirections from `beanie.migrations`; pass batch_size to iterative_migration by name (iterative_migration(models, 5) is a TypeError now).

### Flat names of Document: is_changed, get_changes(), get_settings(), get_link_fields()

Who hits it: code that uses the flat service names of a document (including `Note.deleted_at` and `Note.revision_id`), or fields named like them.

Old (2.2.0):

```python
Note.deleted_at;  Note.revision_id      # query by the service key
note.is_changed;  note.get_changes();  note.rollback()
Note.get_settings().name;  Note.get_link_fields()
```

New (3.0):

```python
note.beanie_state.is_changed
note.beanie_state.changes()
note.beanie_state.rollback()
Note.beanie_model.settings.name
Note.beanie_links.fields
Note.beanie_state.deleted_at
Note.beanie_state.revision_id  # Note.deleted_at and Note.revision_id are gone, not deprecated
Dog.beanie_family.class_id
# the old flat names is_changed, get_changes(), rollback(), get_settings() and get_link_fields() still work and warn: "<old> is deprecated, use <new>. It will be removed in a future release."
# a model field whose name starts with beanie_ gives an error at init_beanie
```

What to do: move to beanie_state, beanie_model, beanie_links and beanie_family; no removal date is set. `Note.deleted_at` and `Note.revision_id` no longer exist. User fields named settings, is_changed, deleted_at or revision_id no longer conflict.

### ExpressionField is FieldRef

Who hits it: code that builds a field reference with ExpressionField.

Old (2.2.0):

```python
from beanie.odm.fields import ExpressionField
ExpressionField("a.b")
```

New (3.0):

```python
from beanie.fields import FieldRef
FieldRef("a.b")
```

What to do: import `FieldRef` from `beanie.fields` (`beanie.odm.fields.ExpressionField` was removed); remember a `FieldRef` is not a `str`, and a FieldRef taken before a second init_beanie keeps the plan of the first call, so take it again.

### Lower case members of MergeStrategy and Granularity

Who hits it: code that uses MergeStrategy.local or Granularity.seconds.

Old (2.2.0):

```python
doc.sync(merge_strategy=MergeStrategy.local)
TimeSeriesConfig(granularity=Granularity.seconds)
```

New (3.0):

```python
from beanie.documents import MergeStrategy
from beanie.settings import Granularity

MergeStrategy.LOCAL, MergeStrategy.REMOTE
Granularity.SECONDS, Granularity.MINUTES, Granularity.HOURS
# old names work with DeprecationWarning; `from beanie import MergeStrategy, Granularity` warns too "MergeStrategy.local is deprecated, use MergeStrategy.LOCAL. ..."
```

What to do: use the upper case members; stored values are unchanged.

### Indexed(type, ...)

Who hits it: code that writes `Indexed(str, unique=True)` as a type.

Old (2.2.0):

```python
name: Indexed(str, unique=True)   # builds a subclass of str with the mark
```

New (3.0):

```python
name: Indexed(
    str, unique=True
)  # DeprecationWarning; returns Annotated[str, Indexed(unique=True)]
from beanie.fields import Indexed  # `from beanie import Indexed` warns too

name: Annotated[str, Indexed(unique=True)]
# no class is built: issubclass or a base class from it do not work
# Nesting Indexed(str, ...) inside Annotated[str, ...] now raises ModelError at init_beanie():
#   slug: Annotated[str, Indexed(str, unique=True)]  # ModelError: Write Annotated[str, Indexed(unique=True)].
```

What to do: write `Annotated[T, Indexed(...)]`; the old form warns. Code that used the result of Indexed(...) as a class must change.

### Document.sync()

Who hits it: code that calls `sync()`.

Old (2.2.0):

```python
await doc.sync(merge_strategy=...)
```

New (3.0):

```python
await doc.refresh(merge_strategy=..., session=None, with_deleted=False)
# sync() still works: DeprecationWarning "Document.sync() is deprecated, use Document.refresh()"
```

What to do: replace `sync()` with `refresh()`; pass merge_strategy by name (it is keyword-only in refresh); strategies and errors are the same.

### get_settings().pymongo_db and pymongo_collection

Who hits it: code that reads the pymongo database or collection from the settings.

Old (2.2.0):

```python
Model.get_settings().pymongo_db
Model.get_settings().pymongo_collection
```

New (3.0):

```python
# both still work with DeprecationWarning
Model.get_pymongo_database()  # follows Database blocks; Model.get_pymongo_database(db) beats the block
Model.get_pymongo_collection()
```

What to do: switch to `Model.get_pymongo_database()` and `Model.get_pymongo_collection()`. `Model.get_settings()` itself is deprecated too (use `Model.beanie_model.settings`).

### beanie migrate and beanie new-migration

Who hits it: scripts that call the old command names.

Old (2.2.0):

```
beanie migrate -uri "$URI" -db shop -p migrations --no-use-transaction
beanie new-migration -n add_things -p migrations
```

New (3.0):

```
beanie migrations run --connection-string "$URI" --database shop --out migrations --no-use-transaction
beanie migrations new -n add_things --out migrations
# the old command lines still run; stderr: "warning: beanie migrate is deprecated, use beanie migrations run. ..."
```

What to do: move to `beanie migrations run` and `beanie migrations new` at your pace; the old option spellings (-uri, -db, -p) still run too; each one raises a Python DeprecationWarning (invisible unless you run Python with -W always or under pytest), and the old command names print one line on stderr. `beanie migrations new` needs the folder to exist, or add `--create`.

### Importing the root command from beanie.executors.migrate

Who hits it: code that imports `migrations` from `beanie.executors.migrate`.

Old (2.2.0):

```python
from beanie.executors.migrate import migrations, migrate, new_migration
```

New (3.0):

```python
# the same line runs, with DeprecationWarning:
# beanie.executors.migrate.migrations is deprecated, use beanie.executors.cli.cli ...
# migrate and new_migration stay in the module
```

What to do: use `beanie.executors.cli.cli` (and `main`) for the group.

### Writing into a nested name of output_document

Who hits it: a migration that writes `output_document.address.city = ...`.

Old (2.2.0):

```python
output_document.address.city = "Paris"  # changed the nested key, no warning
```

New (3.0):

```python
output_document.address.city = "Paris"  # same data, plus DeprecationWarning and a WARNING record (logger beanie.migrations)
# after the deprecation cycle (no date is set) it raises MigrationError
output_document.address = Address(city="Paris")
```

What to do: assign the whole nested value.

## C. Stricter checks

Calls and classes that 2.2.0 accepted without complaint now raise an error that names the fix.

### TimeSeriesConfig with the old and the new rounding name together

Who hits it: code that sets both bucket_rounding_second and bucket_rounding_seconds with different values. **Silent**

Old (2.2.0):

```python
TimeSeriesConfig(bucket_rounding_second=60, bucket_rounding_seconds=120)
# took the new name, no error
```

New (3.0):

```python
# validation error (UsageError inside a pydantic ValidationError)
# hint: Remove bucket_rounding_second and keep bucket_rounding_seconds
# the same value under both names only warns (DeprecationWarning)
# bucket_rounding_second alone also warns (DeprecationWarning)
```

What to do: keep only bucket_rounding_seconds.

### delete() of an object that is not in the database

Who hits it: code that calls delete() on an object whose insert failed (for example a duplicate key), or on a document that was never saved and has no id. **Silent**

Old (2.2.0):

```python
# after a failed insert the object had id None
await doc.delete()   # DeleteResult with n=0, no error
await Product(name="n").delete()   # never saved: the same DeleteResult
```

New (3.0):

```python
# after a failed insert the id stays on the object, the object is marked new
await doc.delete()  # DocumentNotSavedError, hint "Call insert() or save() first, or just drop the object."
await Product(name="n").delete()  # DocumentNotSavedError
# Doc(id=x) built by you is still deleted by that id, as before
```

What to do: do not delete an object whose insert failed or that was never saved; drop it, or save it first.

### Chained comparison, fields of two models, sum/avg/max/min of a non-field

Who hits it: code that writes 1 < P.n < 5, compares fields of two models, or passes a non-field to sum/avg/max/min. **Silent**

Old (2.2.0):

```python
1 < P.n < 5            # {'n': {'$lt': 5}}, first bound lost
P.a == Dog.bark        # False
await find().sum(None)       # 0 ; avg([1, 2]), max({}) gave None
```

New (3.0):

```python
1 < P.n < 5  # QueryError, hint: write And(P.n > 1, P.n < 5)
P.a == Dog.bark  # QueryError "a field of another model"
await find().sum(
    None
)  # QueryError at await, with a hint; same for avg([1, 2]), max({}), Order.sum(1), Order.max(1)
# bool() of a >, >=, <, <= comparison raises the same QueryError
```

What to do: pass a field or an expression to sum/avg/max/min; use And(...) for ranges; test a held filter with "is not None".

### Wrong skip_actions and empty @before_event()

Who hits it: code that passes text or junk as skip_actions, or marks a hook with no events. **Silent** (skip_actions)

Old (2.2.0):

```python
insert(
    skip_actions="BEFORE"
)  # skipped before hooks by accident (substring test)
insert(skip_actions=["nope", 5])  # junk ignored, hooks ran
# @before_event() with no events was accepted and never ran
```

New (3.0):

```python
insert(skip_actions=[Before])  # ["BEFORE"] as a list still works
insert(skip_actions="BEFORE")  # QueryError with a hint, nothing written
# @before_event() with no events: ModelError
# insert(skip_actions=["my_hook"]) with a hook name stays allowed
# insert(skip_actions=["nope"]): a name that no hook of the class has is a QueryError
```

What to do: write skip_actions=[Before] (or a list of hook names) and remove junk items.

### Stored key name with a dot, empty, or starting with $

Who hits it: code that sets a stored key name such as the class key to a name with a dot. **Silent**

Old (2.2.0):

```python
class Settings:
    is_root = True
    class_id = "a.b"  # init_beanie raised nothing; find_all() then returned 0 documents
```

New (3.0):

```python
class Settings:
    is_root = True
    class_key = "a.b"  # init_beanie raises ValidationError for DocumentSettings: class_key, String should match pattern '^[^.$][^.]*$'


# class_key, revision_key and deleted_key: non-empty text, no dot, not starting with $
```

What to do: pick a name without dots. In 3.0 the setting is class_key (2.x: class_id; the old name is still read and gives the same error).

### link_rule must be an enum member

Who hits it: code that passes link_rule as text. **Silent**

Old (2.2.0):

```python
await note.save(link_rule="write")   # no error, no links written
```

New (3.0):

```python
await note.save(link_rule="write")
# UsageError: link_rule must be a member of WriteRules, got 'write'
# hint: Pass one of WriteRules.DO_NOTHING, WriteRules.WRITE
# same for DeleteRules (delete) and RestoreRules (restore)
```

What to do: pass WriteRules.WRITE, DeleteRules or RestoreRules members.

### insert() no longer writes a stored linked document

Who hits it: code that calls `insert()`, `create()`, `insert_one()` or `insert_many()` with `link_rule=WriteRules.WRITE` and expects a change of a stored linked document to be saved. **Silent**

Old (2.2.0):

```python
author.name = "Alice B."  # author is stored
await Post(author=author).insert(link_rule=WriteRules.WRITE)
# the stored author is now "Alice B."
```

New (3.0):

```python
author.name = "Alice B."
await Post(author=author).insert(link_rule=WriteRules.WRITE)
# the stored author is unchanged, the post links it
```

A stored linked document also runs no actions on such an insert. New linked documents are inserted as before; one with an `_id` of your own that is not stored runs its Insert actions, not its Save actions.

A stored back-linked document is not changed either, so it does not point to the new owner.

What to do: call `await author.save()` to change a linked document. For a back link, set the link field on the child and call `save()` on it. `save()` and `replace()` with `link_rule=WriteRules.WRITE` still write linked documents.

### A wrong update() fails at the call

Who hits it: code that builds a bad update and catches the driver error at await.

Old (2.2.0):

```python
q = Pet.find(Pet.name == "a").update({"name": "x"})  # no error here
await q  # ValueError: update only works with $ operators
await Pet.update_all({"$set": 5})  # pymongo WriteError from the server
```

New (3.0):

```python
Pet.find(Pet.name == "a").update({"name": "x"})
# UpdateError: the key 'name' of the update is not an update operator; hint: {"$set": {"name": "x"}}
Pet.update_all(
    {"$set": 5}
)  # UpdateError: the body of '$set' must be a mapping of fields
Pet.find().update()  # UpdateError: no change (also update({}) and update([]))
```

What to do: catch UpdateError (still a ValueError and a TypeError), raised at the call, not at await.

### register_action and hook decorators take enums only

Who hits it: code that passes event names as text, or imports from beanie.odm.actions.

Old (2.2.0):

```python
@register_action(("INSERT",), "BEFORE")
@before_event("INSERT")
from beanie.odm.actions import register_action
```

New (3.0):

```python
@register_action(("INSERT",), "BEFORE")   # ModelError with a hint
@before_event(Insert)                      # strings in before_event/after_event: ModelError
register_action((Insert,), After, parallel=True)   # parallel is new in 3.0, by keyword only; positional: TypeError
# parallel=True on a function that is not async: ModelError
from beanie.actions import register_action   # old path works with a DeprecationWarning
```

What to do: use enum members (Insert, Before, After) and give parallel=True (new in 3.0) by keyword, on async functions only.

### Object of a class with Link or BackLink made before init_beanie

Who hits it: code that makes such an object before init_beanie and catches CollectionWasNotInitialized.

Old (2.2.0):

```python
Owner(
    cat=None
)  # CollectionWasNotInitialized, for every Document made before init_beanie
```

New (3.0):

```python
Owner(cat=None)  # class with Link/BackLink fields: pydantic ValidationError
# .errors()[0]["ctx"]["error"] is an InitError
# hint: "Call init_beanie with Owner in document_models first, then make the object."
# Owner.model_validate(...) and model_validate_json(...) behave the same
```

What to do: call init_beanie first; catch ValidationError for classes with links. A class without links can now be made before init.

### A write on a View is refused at the call

Who hits it: code that updates or deletes through a View.

Old (2.2.0):

```python
View.find().update(...)  # WriteError from the server (code 166)
View.find().delete()  # WriteError from the server (code 166), same for update_one() and delete_one()
View.find_one().replace_one(...)  # AttributeError about a missing setting
```

New (3.0):

```python
View.find().update(
    ...
)  # NotSupportedError with a hint, when the query is built
# same for .delete(), find_one().update_one(...), .delete_one(), .replace_one(...)
```

What to do: write to the source collection; reading a view is unchanged.

### Query cache key and cursor options

Who hits it: code that passes cursor options to count(), distinct() or a link-following query. **Silent** (update, upsert and delete dropped the option)

Old (2.2.0):

```python
# count(), distinct() with batch_size, allow_disk_use, no_cursor_timeout: raw driver error (code 40415)
# update()/upsert()/delete() of such a query dropped the option without a word
```

New (3.0):

```python
# with_deleted is part of the cache key (new in 3.0: 2.2.0 had no with_deleted option on find())
# count(), distinct() and link-following count drop the cursor options
# fetch_links=True with to_list()/exists()/find_one() take batch_size and allow_disk_use
# update()/upsert()/delete() of such a query raise QueryError with a hint
```

What to do: leave cursor options out of find() when you write. See docs/odm/query-options.md.

### init_beanie fails on a MongoDB server older than 6.0

Who hits it: anyone who runs Beanie on MongoDB 5.0 or older.

Old (2.2.0):

```python
await init_beanie(database=db, ...)   # no version check: it went through, then worked or failed later with a server error
```

New (3.0):

```python
await init_beanie(database=db, ...)   # on a 5.0.21 server:
# MongoDBVersionError('Beanie 3 needs MongoDB 6.0 or newer, the server is 5.0.21')
# fast_start=True makes no server calls and does not check
```

What to do: use MongoDB 6.0 or newer.

### Settings of a call are keyword-only

Who hits it: code that passes session, bulk_writer, link_rule and the like by position.

Old (2.2.0):

```python
await doc.replace(
    session
)  # session went into ignore_revision, the revision was not checked
await doc.delete(session)
await init_beanie(
    db, None, [Note], True
)  # database, connection_string, document_models, allow_index_dropping
```

New (3.0):

```python
await doc.replace(session)  # a positional setting: TypeError
await doc.delete(session)  # TypeError
await init_beanie(db, None, [Note], True)  # TypeError
# write them by name:
await doc.replace(session=session)
await doc.delete(session=session)
await init_beanie(db, [Note], allow_index_dropping=True)
# data stays positional: Note.find(Note.status == "new").limit(5), Note.get(note_id)
```

What to do: pass session, bulk_writer, link_rule, skip_actions, skip_actions_on, ignore_revision, with_deleted, hard, fetch_links and the like by name.

### A subclass not given to init_beanie refuses to work

Who hits it: code that gives only the parent Document, View or UnionDoc to init_beanie and uses a subclass.

Old (2.2.0):

```python
class Animal(Document): ...        # init_beanie(document_models=[Animal])
class Dog(Animal): ...
await Dog.find_all().to_list()     # worked through the settings of Animal
```

New (3.0):

```python
# CollectionNotInitializedError: "Dog is not set up"
# hint: "Call init_beanie with Dog in document_models first. A subclass is set up on its own, not with its parent."
await init_beanie(database=db, document_models=[Animal, Dog])
```

What to do: add every subclass (also of a View) to document_models. A projection model is a plain pydantic model, not a subclass.

### update, upsert and delete refuse find options a write cannot use

Who hits it: code that sets ignore_cache, max_time_ms and similar options on find() before a write. **Silent**

Old (2.2.0):

```python
await Product.find(Product.price > 3, ignore_cache=True).update(
    Set({Product.price: 4})
)
# ran; ignore_cache, max_time_ms, nesting_depth, batch_size and the like were dropped silently
```

New (3.0):

```python
# QueryError: update() does not take ignore_cache from the query: a write does not read the query cache.
# hint: Leave ignore_cache out of the write call and out of find().   (before anything is sent to the server)
# same for max_time_ms, nesting_depth, batch_size; projection_model is still accepted
```

What to do: leave the option out of find(); to limit a write, await it inside "with pymongo.timeout(seconds):". See docs/odm/query-options.md.

### find_one(sort=...) is checked like sort() of find()

Who hits it: code that gives find_one a dict sort, a repeated field, or other odd sort values.

Old (2.2.0):

```python
await Product.find_one(sort="-price")  # TypeError from pymongo
await Product.find_one(
    sort=[("a", 1), ("a", -1)]
)  # sent to the driver as it was
await Product.find_one(sort={"a": 1})  # worked
```

New (3.0):

```python
await Product.find_one(sort="-price")  # works now
Item.find_one(
    sort=[("a", 1), ("a", -1)]
)  # QueryError: the sort names the field 'a' twice
await Product.find_one(sort={"a": 1})  # QueryError (use ("a", 1))
# also QueryError: the text "id", a None key, an empty sort, a direction not 1 or -1
```

What to do: name each field once and use (field, direction) pairs.

### upsert() needs a document of the model as on_insert

Who hits it: code that passes on_insert=None or a dict, or queues upsert with on_insert on a bulk_writer.

Old (2.2.0):

```python
await Product.find(Product.name == "Milka").upsert(
    Set({Product.price: 3}), on_insert=None
)  # plain update
await Product.find(...).upsert(
    Set(...), on_insert={"name": "Milka"}
)  # TypeError at await
```

New (3.0):

```python
Product.find(...).upsert(
    Set(...), on_insert=None
)  # UpdateError at the call
# "on_insert must be an instance of Product, got ..."
Product.find(...).upsert(Set(...), on_insert={"name": "Milka"})  # same
# upsert with on_insert queued on a bulk_writer: UpdateError
# On insert, upsert(..., on_insert=doc) now returns WriterResult (with upserted_id=doc.id,
# upserted_count=1), not the inserted Document instance.
```

What to do: pass a Product as on_insert; use update() where you used on_insert=None as "update only".

### Unknown Settings attribute is refused at init (also fastapi-users-db-beanie)

Who hits it: code with a Settings class that has an attribute Beanie does not know. This includes the User and AccessToken documents of fastapi-users-db-beanie (their Settings has email_collation).

Old (2.2.0):

```python
class Gone(Document):
    class Settings:
        gone_option = 1  # init ok


init_beanie(
    database=db, document_models=[User, AccessToken]
)  # worked (Settings has email_collation)
# init_beanie(..., strict_settings=False) was a TypeError: the option is new in 3.0
```

New (3.0):

```python
# init_beanie raises ModelError: "Gone.Settings has attributes Beanie does not know: 'gone_option'. ..."
# ModelError: User.Settings has attributes Beanie does not know: 'email_collation'
await init_beanie(
    database=db, document_models=[Gone], strict_settings=False
)  # accepted
init_beanie(
    database=db, document_models=[User, AccessToken], strict_settings=False
)
```

What to do: remove the attribute, or pass strict_settings=False (new in 3.0). See docs/batteries/auth.md.

### skip(-5) and limit(-5)

Who hits it: code that passes a negative number to skip() or limit(). **Silent** (limit)

Old (2.2.0):

```python
Note.find().skip(-5)  # OperationFailure at the read
Note.find().limit(
    -5
)  # returned 5 rows (the driver reads the absolute value)
```

New (3.0):

```python
Note.find().skip(-5)    # QueryError at the call
Note.find().limit(-5)   # QueryError at the call
```

What to do: pass a number of 0 or more.

### fetch_link of an unknown name

Who hits it: code that calls fetch_link with a name that is not a link field. **Silent**

Old (2.2.0):

```python
await doc.fetch_link("nope")   # None
```

New (3.0):

```python
await doc.fetch_link(
    "nope"
)  # QueryError naming the class and its link fields
```

What to do: pass the name of a link field.

### find_all(SomeClass)

Who hits it: code that passes a class as the first argument of find_all().

Old (2.2.0):

```python
Note.find_all(Owner)   # passed, failed later with a TypeError of the driver
```

New (3.0):

```python
Note.find_all(Owner)
# QueryError "skip() takes a whole number, got the class Owner. A projection model is the keyword projection_model, not an argument of skip()."
```

What to do: write find_all(projection_model=Owner).

### id annotated int | str

Who hits it: code with a Document whose id is annotated with more than one type. **Silent**

Old (2.2.0):

```python
class Item(Document):
    id: int | str   # init ok, no warning
```

New (3.0):

```python
# init_beanie raises ModelError: "Item.id is annotated with more than one type (int, str). An id has one type: ..."
```

What to do: use one id type, for example id: int.

### Missing required id: the error is at id

Who hits it: code that builds a Document with a custom required id (id: str) without it and reads the location of the error, or that reads the validation JSON schema of the model (FastAPI request documentation).

Old:

```python
class Booking(Document):
    id: str
    label: str


Booking(label="x")  # ValidationError, loc ("_id",)
Booking.model_json_schema(mode="validation")["required"]  # ["_id", "label"]
```

New (3.0):

```python
Booking(label="x")   # ValidationError, loc ("id",)
Booking.model_json_schema(mode="validation")["required"]   # ["id", "label"]
# id and _id both given to model_validate: id wins (_id won before)
```

What to do: check the location ("id",); send id in a request body (_id is still read when id is not given).

### hidden marker in json_schema_extra

Who hits it: code with a field that has json_schema_extra={"hidden": True}.

Old (2.2.0):

```python
class Hid(Document):
    a: int = Field(
        0, json_schema_extra={"hidden": True}
    )  # init ok, DeprecationWarning "'hidden=True' is deprecated, please use 'exclude=True'"
```

New (3.0):

```python
# init_beanie raises ModelError: "Hid.a has json_schema_extra={'hidden': True}. Beanie does not hide a field with this marker: use Field(exclude=True) ..."
await init_beanie(
    database=db, document_models=[Hid], ignore_hidden_marker=True
)  # the key stays a plain schema extra
```

What to do: write Field(exclude=True). If the key is yours and means something else, pass ignore_hidden_marker=True.

### replace_many([]) and insert_many([])

Who hits it: code that passes an empty list.

Old (2.2.0):

```python
await Note.replace_many([])   # did nothing
await Note.insert_many([])    # TypeError of the driver
```

New (3.0):

```python
await Note.replace_many([])   # QueryError
await Note.insert_many([])    # QueryError
```

What to do: guard empty lists before the call.

### A link to a class not given to init_beanie

Who hits it: code with `Link[Owner]` or `Link["Owner"]` where `Owner` is not in `document_models`, and code where no class named Owner exists.

Old (2.2.0):

```python
cat: Link[
    "Owner"
]  # no class Owner anywhere: pydantic ValidationError at init_beanie ("Input should be a subclass of BaseModel")
cat: Link[
    Owner
]  # class Owner defined but not in document_models: no error at init_beanie; the first use raised CollectionWasNotInitialized
```

New (3.0):

```python
cat: Link[
    "Owner"
]  # init_beanie raises LinkTargetNotListedError: names the field and the class, and says what to add
cat: Link[Owner]  # the same error, at init_beanie, not at the first use
```

The rule: every class that a link points to must be listed in `document_models` of the call. It holds for `Link`, `BackLink`, lists, optional links and links inside embedded models.

What to do: add the target class to document_models.

### sort() with a wrong key

Who hits it: code that calls `sort()`, `sort(None)`, `sort("+price", "-price")`, `sort(("price", 5))` or `sort("id")`. **Silent** (all but the direction 5)

Old (2.2.0):

```python
Product.find().sort()                    # gave the query back
Product.find().sort(None)                # gave the query back
Product.find().sort("+price", "-price")  # the driver got both, the last won
Product.find().sort(("price", 5))        # OperationFailure at the read
Product.find().sort("id")                # ran
```

New (3.0):

```python
Product.find().sort()  # QueryError at the call
Product.find().sort(None)  # QueryError at the call
Product.find().sort(
    "+price", "-price"
)  # QueryError at the call: the field is named twice
Product.find().sort(
    ("price", 5)
)  # QueryError at the call: a direction is 1 or -1
Product.find().sort("id")  # QueryError at the call: the stored name is _id
```

What to do: give each field once, use 1 or -1 as the direction, and sort by the field instead of the text "id", for example Product.id.

### insert_one with bulk_writer and session

Who hits it: code that passes both `bulk_writer` and `session` to `insert_one`. **Silent**

Old (2.2.0):

```python
await Product.insert_one(
    p, bulk_writer=writer, session=session
)  # session ignored
```

New (3.0):

```python
await Product.insert_one(
    p, bulk_writer=writer, session=session
)  # NotSupportedError
```

What to do: give the session to the BulkWriter, not to `insert_one`.

### None for a required PydanticObjectId or Link field

Who hits it: code that builds a document with None in a required id or Link field. **Silent**

Old (2.2.0):

```python
# from beanie.fields import Link, PydanticObjectId
Owner(
    car=None
)  # accepted; a random id was made for a PydanticObjectId field
```

New (3.0):

```python
Owner(car=None)   # ValidationError
```

What to do: make the field Optional if None is allowed.

### And, Or, Nor, Not, In, NotIn, All with a wrong operand

Who hits it: code that passes a value that is not a filter expression or dict to a query operator.

Old (2.2.0):

```python
await Cart.find(Or(Cart.a == 1, True)).to_list()  # OperationFailure at run
await Cart.find(In(Cart.a, 5)).to_list()  # OperationFailure at run
Not(5).query  # TypeError when read (Not(5) itself did not raise)
await Cart.find(And(5)).to_list()  # TypeError at run (And(5).query gave 5)
```

New (3.0):

```python
(
    In(Cart.a, 5),
    NotIn(Cart.a, 5),
    All(Cart.a, 5),
    Not(5),
)  # QueryError in the constructor
Or(
    Cart.a == 1, True
)  # And, Or, Nor: the constructor and find(...) raise nothing
Or(Cart.a == 1, True).query  # QueryError when .query is read
await Cart.find(
    Or(Cart.a == 1, True)
).to_list()  # QueryError when the find runs
```

What to do: pass filter expressions or dicts only.

### A None search criterion

Who hits it: code that passes None to `find` or `find_one`, for example `cond if flag else None`.

Old (2.2.0):

```python
await Product.find(
    None
).to_list()  # AttributeError: 'NoneType' object has no attribute 'items'
await Product.find_one(None)  # AttributeError
```

New (3.0):

```python
await Product.find(
    Product.price > 3 if flag else None
)  # QueryError: a search criterion is None
await Product.find(*([cond] if flag else []))  # right
```

What to do: leave the criterion out when you do not want it.

### A wrong projection_model

Who hits it: code that passes something that is not a model class as `projection_model`.

Old (2.2.0):

```python
Product.find(
    projection_model="x"
)  # AttributeError at the await; the same for 5, 0 and ""
```

New (3.0):

```python
Product.find(
    projection_model="x"
)  # QueryError at the find() call, also for falsy values
```

What to do: pass a pydantic model class or leave the argument out.

### find, find_many and find_one check their arguments at the call

Who hits it: code that passes a wrong type as criterion, session, flag or depth.

Old (2.2.0):

```python
# these passed silently or failed later in the driver
Model.find(5)
Model.find(session=not_a_session)
Model.find(fetch_links="x")
Model.find(nesting_depth=1.0)
```

New (3.0):

```python
Model.find(
    5
)  # QueryError: criterion 1 is int, give a dict or a field expression
Model.find(
    session=not_a_session
)  # UsageError: session= takes a client session or None
Model.find(fetch_links="x")  # UsageError: fetch_links= takes True or False
Model.find(
    nesting_depth=1.0
)  # UsageError: nesting_depth= takes a whole number, zero or more
```

What to do: pass a dict or field expression, a real session, real bool flags and non-negative int depths. A test double for a session now needs `spec=AsyncClientSession`.

### distinct takes session by name and checks the key

Who hits it: code that calls `distinct` with a session by position, or with `"id"` or the Python name of an aliased field.

Old (2.2.0):

```python
await Product.find().distinct("name", session)  # worked
await Product.find().distinct("id")  # []  (the stored name is _id)
```

New (3.0):

```python
await Product.find().distinct("name", session=session)
await Product.find().distinct(
    "id"
)  # QueryError: 'id' is not the name of a stored field ... write '_id'
await Product.find().distinct(
    5
)  # QueryError: the key of distinct must be text
```

What to do: pass `session=` by name and write the stored field name.

### Wrong arguments to aggregates, skip, limit, find_all and the many methods

Who hits it: code that passes a bad value to `sum`, `max`, `skip`, `limit`, `find_all`, `replace_many` or `insert_many`. **Silent**

Old (2.2.0):

```python
Order.sum(
    1
)  # 0 with rows, None on an empty collection ; max(1) gave None too
skip(-5)  # OperationFailure at the read ; limit(-5) returned 5 rows
find_all(
    Owner
)  # class taken as skip, TypeError from the driver at the await
replace_many([])  # nothing ; insert_many([]) TypeError
```

New (3.0):

```python
skip(-5)
limit(
    -5
)  # QueryError at the call: "skip() takes zero or a positive number, got -5"
find_all(
    Owner
)  # QueryError: "skip() takes a whole number, got the class Owner ..."
replace_many([])
insert_many([])  # QueryError
```

What to do: fix the arguments.

### Links

#### fetch_link of a field that is not a link

Who hits it: code that calls `fetch_link` with a plain field name or a name that does not exist. **Silent**

Old (2.2.0):

```python
await doc.fetch_link("name")   # "name" is a plain field: nothing happens
await doc.fetch_link("nope")   # nothing happens
```

New (3.0):

```python
await doc.fetch_link("name")
# QueryError: 'name' is not a link field of Owner, so fetch_link() cannot load it. Link fields of Owner: target
```

What to do: give a link field name or drop the call.

#### Write or Python-mode dump with a Link to a class that was not initialized

Who hits it: code that links to a class that is missing from `init_beanie`.

Old (2.2.0):

```python
# Door has lock: Link[Lock]; Lock is not passed to init_beanie
# an object of the class (Lock(...)) already raised CollectionWasNotInitialized at insert()
# a link kept as a bare reference (Link(DBRef(...), Lock)) was inserted without a word
```

New (3.0):

```python
await Door(
    lock=...
).insert()  # CollectionNotInitializedError at once, nothing written
# a link kept as a bare reference (Link(DBRef(...), Lock)) is still inserted: no object of the class is touched
```

What to do: pass every linked class to `init_beanie`.

#### Link[int] at declaration and Link["Owner"] at init_beanie

Who hits it: code that declares a Link to a type that is not a document, or a string link target that is not listed.

Old (2.2.0):

```python
class A(Document):
    x: Link[int]  # class accepted


class B(Document):
    owner: Link[
        "Owner"
    ]  # declaration fine; init_beanie raised a pydantic ValidationError "Input should be a subclass of BaseModel"
```

New (3.0):

```python
x: Link[int]  # ModelError at declaration
owner: Link[
    "Owner"
]  # declaration fine; init_beanie raises LinkTargetNotListedError, names the field and the class
```

What to do: link only to document classes and list them in `init_beanie`.

### Init

#### Two independent classes on one collection

Who hits it: code with two Document classes that are not in one family and use the same collection name. **Silent**

Old (2.2.0):

```python
await init_beanie(
    db, document_models=[A, B]
)  # A and B share a collection: accepted
```

New (3.0):

```python
await init_beanie(db, document_models=[A, B])   # InitError
```

What to do: give each class its own collection.

#### Subclass without its own Settings.name under a named parent

Who hits it: code with a `Document` subclass (outside an `is_root = True` family) that omits its own `Settings.name` (or sets it to `None` / `""`, or inherits `Parent.Settings` without declaring `name`) while an ancestor `Document` declares `Settings.name`.

Old (2.2.0):

```python
class Garage(Document):
    class Settings:
        name = "garages"


class BigGarage(Garage):
    floors: int = 2


await init_beanie(
    db, document_models=[Garage, BigGarage]
)  # BigGarage inherited "garages"
```

New (3.0):

```python
await init_beanie(db, document_models=[Garage, BigGarage])
# InitError: BigGarage inherits from Garage (which sets Settings.name = 'garages')
# outside an is_root class family, but does not declare its own Settings.name.
```

What to do: declare `Settings.name` explicitly on the subclass for its own collection (note: two independent classes cannot share one collection name in v3; if only the subclass is stored, move `Settings.name` from the base to the subclass), or set `is_root = True` on the parent's `Settings` if they share a polymorphic family. Built-in `beanie.auth` base models (such as `User`) still give subclasses their own default collection name without requiring `Settings.name`.

#### A second class with the same name in a family

Who hits it: code that defines `class Car(Vehicle)` twice, for example after a reload or a copy in a test module. **Silent**

Old (2.2.0):

```python
# the second class silently took the id "Vehicle.Car"
```

New (3.0):

```python
await init_beanie(
    db, document_models=[Vehicle, Car, Car2]
)  # InitError with a hint naming both classes
# a class name must be unique among the models of one init_beanie call, whatever the module
# the same holds for a later init_beanie call: init_beanie(db, document_models=[Car2]) after [Vehicle, Car]
# gives InitError too. The same class defined again (a reload) still replaces the earlier one.
```

What to do: rename or remove the duplicate class, or give it another `Settings.class_value`.

#### A subclass that is not given to init_beanie

Who hits it: code that sets up a Document or a View and uses a subclass of it without listing the subclass. **Silent**

Old (2.2.0):

```python
class Animal(Document): ...        # init_beanie(document_models=[Animal])
class Dog(Animal): ...
await Dog.find_all().to_list()     # worked through the settings of Animal
```

New (3.0):

```python
await Dog.find_all().to_list()
# CollectionNotInitializedError: "Dog is not set up", hint "Call init_beanie with Dog in document_models first."
await init_beanie(database=db, document_models=[Animal, Dog])
```

What to do: put every subclass in `document_models`; the same holds for View subclasses (ViewNotInitializedError). A projection model is a plain pydantic model, not a subclass.

#### Unknown Settings attributes and strict_settings

Who hits it: code with a Settings class that has an attribute Beanie does not know, for example the `email_collation` of fastapi-users-db-beanie.

Old (2.2.0):

```python
init_beanie(database=db, document_models=[User, AccessToken])   # init ok
```

New (3.0):

```python
init_beanie(database=db, document_models=[User, AccessToken])
# ModelError: User.Settings has attributes Beanie does not know: 'email_collation'.
init_beanie(
    database=db, document_models=[User, AccessToken], strict_settings=False
)
```

What to do: remove the unknown attribute, or pass `strict_settings=False`.

#### MongoDB older than 6.0

Who hits it: code that runs `init_beanie` against a server older than 6.0.

Old (2.2.0):

```python
# init went through on any server and failed later with an odd error, or worked by luck
```

New (3.0):

```python
await init_beanie(database=db, ...)
# MongoDBVersionError('Beanie 3 needs MongoDB 6.0 or newer, the server is 5.0.21')
# also every database of connection_strings; fast_start=True makes no server calls and no check
```

What to do: upgrade the server to 6.0 or newer.

#### Other declaration and init checks

Who hits it: code with `id: int | str`, a non-model in `document_models` or `cache_capacity=0`.

Old (2.2.0):

```python
id: int | str  # init ok
init_beanie(db, document_models=[not_a_model])  # AttributeError
cache_capacity = 0  # KeyError 'dictionary is empty' at the first get()
```

New (3.0):

```python
id: int | str              # ModelError from init_beanie
init_beanie(db, document_models=[not_a_model])   # InitError
cache_capacity=0           # works
```

What to do: fix the declaration.

### Updates and writes

#### update() on a document with unsaved changes

Who hits it: code on a model with `use_state_management = True` that edits a field and then calls `update()` on the same object. **Silent**

Old (2.2.0):

```python
c = await Cart.get(id)
c.a = 50
await c.update(
    Set({Cart.b: 2})
)  # the object was replaced by the stored row; the edit was lost
```

New (3.0):

```python
await c.update(Set({Cart.b: 2}))
# UsageError: the document has unsaved changes, update() would lose them. (hint: Call save_changes() first, then update().)
```

What to do: call `await c.save_changes()` first, or do not edit before `update()`. A model without state management is not affected.

#### response_type with an unknown value

Who hits it: code that passes a text such as `response_type="typo"` to an update.

Old (2.2.0):

```python
await q.update(
    Set({Cart.a: 1}), response_type="typo"
)  # accepted, read as NEW_DOCUMENT
```

New (3.0):

```python
await q.update(Set({Cart.a: 1}), response_type="typo")   # UpdateError
```

What to do: pass a member of `UpdateResponse`.

#### Decimal with more than 34 digits and dict keys 1 and "1"

Who hits it: code that stores a very long Decimal, or a dict with both 1 and "1" as keys. **Silent** (dict keys)

Old (2.2.0):

```python
{1: "a", "1": "b"}   # the last wins silently
await Doc(d=Decimal("1" * 40)).insert()   # decimal.Inexact
```

New (3.0):

```python
{1: "a", "1": "b"}   # ModelError
await Doc(d=Decimal("1" * 40)).insert()   # ModelError (more than 34 digits)
```

What to do: use one key type per dict and a Decimal of at most 34 digits.

#### Document.validate_self takes no session

Who hits it: code that passes a session to `validate_self`. **Silent**

Old (2.2.0):

```python
await doc.validate_self(session)   # ran and dropped the argument
```

New (3.0):

```python
await doc.validate_self(session)  # TypeError
await doc.validate_self(
    skip_actions=...
)  # only skip_actions and skip_actions_on are accepted
```

What to do: drop the extra argument.

### Keyword-only settings

#### save() settings by name

Who hits it: code that passes `session`, `link_rule` or `ignore_revision` to `save` by position.

Old (2.2.0):

```python
await doc.save(session)
await doc.save(session, WriteRules.WRITE, True)
```

New (3.0):

```python
await doc.save(session)  # TypeError (takes 1 positional argument)
await doc.save(
    session=session, link_rule=WriteRules.WRITE, ignore_revision=True
)
```

What to do: pass settings by name.

#### create, insert_one, insert_many, replace_many, delete_all settings by name

Who hits it: code that passes a session or other setting to these methods by position.

Old (2.2.0):

```python
await Product.insert_one(p, session)
await Product.insert_many([p], session)
```

New (3.0):

```python
await Product.insert_one(p, session)  # TypeError
await Product.insert_one(
    p, session=session
)  # the documents stay positional, every setting is keyword-only
```

What to do: write `session=session`, `bulk_writer=writer`.

#### get, set, inc, current_date settings by name

Who hits it: code that passes a session or flag to these methods by position.

Old (2.2.0):

```python
await Product.get(id, session)
await Product.get(id, None, True)
await doc.inc({"n": 1}, session)
```

New (3.0):

```python
await Product.get(id, session)   # TypeError
await Product.get(id, session=session, ignore_cache=True)
await doc.inc({"n": 1}, session=session)
```

What to do: pass settings by name.

#### Link.fetch, delete_many, aggregate settings by name

Who hits it: code that passes settings to these methods by position.

Old (2.2.0):

```python
await link.fetch(True)
await Product.find(...).delete_many(session)
Product.find(...).aggregate(pipe, None, session)
```

New (3.0):

```python
await link.fetch(True)   # TypeError
await link.fetch(fetch_links=True)
await Product.find(...).delete_many(session=session)
Product.find(...).aggregate(pipe, session=session)
```

What to do: pass `fetch_links`, `session`, `bulk_writer`, `ignore_cache` by name.

#### BulkWriter and bulk_writer settings by name

Who hits it: code that passes a session or flag to these by position.

Old (2.2.0):

```python
BulkWriter(session); BulkWriter(None, False)
Product.bulk_writer(session)
```

New (3.0):

```python
BulkWriter(session)   # TypeError
BulkWriter(session=session, ordered=False)
Product.bulk_writer(session=session)
```

What to do: pass settings by name.

#### find_all, avg, sum, min, max, update and delete queries settings by name

Who hits it: code that passes settings to these methods by position.

Old (2.2.0):

```python
Product.find_all(0, 10, None, None, session)
Product.avg(Product.price, session, True)
Product.find(...).inc({"n": 1}, session)
Product.find(...).delete(session)
```

New (3.0):

```python
# skip, limit, sort, projection_model, field, expression stay positional; every setting is keyword-only
Product.find_all(skip=0, limit=10, session=session)
Product.avg(Product.price, session=session, ignore_cache=True)
Product.find(...).inc({"n": 1}, session=session)
Product.find(...).delete(session=session)
```

What to do: pass settings by name.

#### Text and iterative_migration settings by name

Who hits it: code that passes `language`, `case_sensitive` or `batch_size` by position.

Old (2.2.0):

```python
Text("coffee", "en", True)
iterative_migration([Doc], 500)
```

New (3.0):

```python
Text("coffee", language="en", case_sensitive=True)
iterative_migration([Doc], batch_size=500)
# the **kwargs of save, set, inc, current_date, UpdateOne and Indexed are now named **pymongo_kwargs
```

What to do: pass settings by name.

### Migrations

### migrations new into a folder that does not exist

Who hits it: code or scripts that create a migration in a folder that is not there yet.

Old (2.2.0):

```python
# beanie new-migration -n x -p newdir   (newdir missing)
# FileNotFoundError: ... 'newdir/20261208195649_x.py', exit 1, no folder
```

New (3.0):

```python
# beanie migrations new -n x --out newdir3   (the old name new-migration and the option -p still work)
# Error: The migration folder newdir3 does not exist. Check the path given with --out, or add --create to make the folder.   (exit 1)
# with --create: "Created the folder newdir3", exit 0
```

What to do: create the folder first, or add `--create`.

## D. Changed results and messages

The call still works; its result, its error class or its text is different.

### Two wrong calls of init_beanie raise Beanie errors

Who hits it: code that calls init_beanie with a connection string without a database name, or has a custom_init that is not an async classmethod.

Old (2.2.0):

```python
init_beanie(
    connection_string="mongodb://localhost:27017", document_models=[A]
)


# pymongo.errors.ConfigurationError "No default database name defined or provided."
class B(Document):
    def custom_init(
        cls,
    ): ...  # TypeError "B.custom_init() missing 1 required positional argument: 'cls'"
```

New (3.0):

```python
# InitError: the connection string needs a database name, for example mongodb://localhost:27017/shop
# ModelError: B: custom_init must be an async classmethod: async def custom_init(cls)
```

What to do: catch InitError instead of ConfigurationError (it is not caught any more). ModelError is also a TypeError, so an old except TypeError still catches it. Both are BeanieError.

### Text of a database error is short and fixed

Who hits it: code that reads the index name or the value from str(e) of a database error.

Old (2.2.0):

```python
try:
    await User(email="ann@example.com").insert()
except DuplicateKeyError as e:
    print(
        e
    )  # E11000 duplicate key error collection: db.User index: email_1 dup key: { email: "ann@example.com" }, full error: {...}
```

New (3.0):

```python
except DuplicateKeyError as e:   # still caught
    print(e)                     # duplicate key (code 11000)
    print(e.__cause__)           # the full driver error, with the value
    print(e.code, e.beanie_code) # 11000 duplicate_key
```

What to do: read str(e.__cause__) for the driver text. e.code and e.details stay the driver's, and details can hold the value, so do not show it to a client.

### aggregate() of a find takes the options of the find

Who hits it: code that sets hint, collation or max_time_ms on find() and then calls aggregate().

Old (2.2.0):

```python
Note.find(..., collation=C, hint="idx", max_time_ms=5000).aggregate([...])
# only the pipeline was sent: hint, collation and maxTimeMS of the find were lost
```

New (3.0):

```python
# the aggregation sends hint, maxTimeMS and collation of the find
# if the aggregation has no projection of its own, the projection of the find is the model of the result
```

What to do: check that the options you set on the find are the ones you want on the aggregation.

### Dump of a document with links has one shape

Who hits it: code that reads ["id"] or ["collection"] of an unfetched link in model_dump() or model_dump_json(), or passes the beanie_links context key. **Silent**

Old (2.2.0):

```python
# JSON, unfetched link: "owner": {"id": "...", "collection": "<collection name of the class>"}
# python mode: pet.model_dump()["owner"] is the Link object
# model_dump() took the context key beanie_links; a cycle in python mode was not cut
```

New (3.0):

```python
doc.model_dump()["owner"]  # DBRef("owner", ObjectId("..."))
json.loads(doc.model_dump_json())[
    "owner"
]  # {"$ref": "owner", "$id": "..."}
# a fetched link is dumped whole; a document already being dumped above is cut to the same reference (no loop)
# validation reads {"$ref", "$id"}; the old {"id", "collection"} is still read
# an unfetched back link of a document read from the database is dumped as an empty list (None for a single one); 2.2.0 wrote [{"collection": ...}]. {"collection": ...} appears only for a BackLink object built by hand
```

What to do: read .collection and .id of the DBRef, or ["$ref"] and ["$id"] in JSON; for a light dump read the document without fetch_links. In JSON with `by_alias=True` (the FastAPI default), the id key of a fetched linked document is `_id` (2.2.0 wrote `id`).

### init_beanie awaits custom_init of a parent that is not in the list

Who hits it: a parent class with an async classmethod custom_init, and init_beanie called with only the child. **Silent**

Old (2.2.0):

```python
# class P(Document) is_root with async classmethod custom_init; class C(P)
await init_beanie(database=db, document_models=[C])
# CALLS == ['C']   (the parent was not awaited)
```

New (3.0):

```python
# a parent outside the list counts as listed
# CALLS == ['P', 'C']; a parent that is also in the list still runs once
```

What to do: remove or guard the parent hook if it must not run, for example a cache warm-up nobody listed.

### InvalidIdError for a text that is not the id of its model

Who hits it: code that sends a bad id text to the data service of Beanie (beanie.platform.access, for example the `_id` of a filter).

Old (2.2.0):

```python
# a bad id text gave a ValidationError, a ModelError or an AccessError, with different texts
```

New (3.0):

```python
from beanie.exceptions import (
    InvalidIdError,
)  # beanie_code "invalid_id_value"
# InvalidIdError is both AccessError and ModelError
# the pydantic ValidationError is its __cause__; the hint names the expected id type
# model validation is not changed: Ref.model_validate({"t": "abc"}) for a link to a class with an int id
# still raises a pydantic ValidationError, and its message now holds the text of InvalidIdError
```

What to do: for the data service, catch InvalidIdError (or ModelError, AccessError). Keep catching ValidationError around model validation.

### Error text for a name that starts with an underscore

Who hits it: code that reads a name that starts with an underscore on a field of a linked class, such as Order.customer._class_id.

Old (2.2.0):

```python
Pet._class_id             # gave None, no refusal
Pet._unknown              # plain AttributeError
Order.customer._class_id  # plain AttributeError "_class_id"
```

New (3.0):

```python
Order.customer._class_id  # UnknownFieldError (a QueryError); the text points to Customer.beanie_state.deleted_at, Customer.beanie_state.revision_id, Customer.beanie_family.class_key
Order._class_id  # on the model class itself: a plain AttributeError
```

What to do: use the names in the error text. The text is in the Rust core, so rebuild or reinstall beanie-core to get it.

### Error of an iterative migration batch is wrapped

Who hits it: code that catches the error of a migration batch by the driver class.

Old (2.2.0):

```python
# the raw pymongo.errors.BulkWriteError came out of the run (for example E11000 on a unique index)
```

New (3.0):

```python
# BulkWriteDriverError: an instance of BulkWriteError and of ExternalError, with the driver error in __cause__
# the command prints "Error: bulk write failed (code 65). ..."
```

What to do: nothing for `except BulkWriteError`; use ExternalError for one except of all outside failures.

### Cache of a model is cleared by Beanie writes and by iterative migration

Who hits it: a model with use_cache = True that is written or migrated while the cache is warm. **Silent**

Old (2.2.0):

```python
# use_cache = True: no write cleared the cache, only the expiration time did
# a read after iterative_migration could return the old row
```

New (3.0):

```python
# the writes of Beanie, and the migration (the cache of the model it writes), clear the cache
```

What to do: remove code that clears the cache by hand after a write or a migration.

### Filters, cursors and copies

Who hits it: code that stores a dict with a dotted key as data in a filter, deep-copies an operator, or reads update_query.

Old (2.2.0):

```python
Order.payload == {
    "customer.x": 1
}  # a dict with a dotted key as DATA was taken for a link criterion and rewritten
copy.deepcopy(
    Or(Order.n == 1)
)  # copies of operators gave a dict, not an Or
```

New (3.0):

```python
# the walk over a filter goes only into And, Or, Nor, Not and elemMatch; dotted data keys are kept
# copy.copy and copy.deepcopy of an operator give an operator of the same type
# to_list(n) closes the server cursor it opened
```

What to do: nothing; remove any workaround for dotted keys or operator copies.

### Document.set, inc and current_date are async def

Who hits it: code that checks these methods with inspect.iscoroutinefunction.

Old (2.2.0):

```python
inspect.iscoroutinefunction(Document.set)   # False
```

New (3.0):

```python
inspect.iscoroutinefunction(Document.set)   # True, like Document.update
await product.set(...)                      # works as before
```

What to do: nothing for code that awaits these calls.

### A failed init_beanie() leaves no half-configured class

Who hits it: code that catches an error of init_beanie and keeps using the classes, or catches OperationFailure of a failed index creation.

Old (2.2.0):

```python
# init_beanie() failed (for example ViewChangedError): classes set up before the failing one stayed configured
# a failed index creation raised pymongo OperationFailure (code 86 for an index name conflict); str(e) was the server text
```

New (3.0):

```python
# every class and view set up in that call is put back to the state before the call
# a class set up by an earlier successful init_beanie() stays usable
# OperationFailureDriverError: still an OperationFailure and an ExternalError; .code and .details kept
# str(e) is "operation failed (code 86)"; the server text is in e.details["errmsg"]
```

What to do: read e.details["errmsg"] for the server text; do not test type(e) is OperationFailure.

### View pipeline with a native uuid.UUID on a client without uuidRepresentation

Who hits it: a view whose pipeline holds a uuid.UUID, on a client without uuidRepresentation.

Old (2.2.0):

```python
# a bare driver ValueError when the view was created
```

New (3.0):

```python
# InitError naming the view: set uuidRepresentation on the client, or write the value as bson.Binary.from_uuid(value)
```

What to do: nothing for `except ValueError` (InitError is also a ValueError); catch InitError to tell it from other errors, or set uuidRepresentation.

### An unknown driver option on a one-row write with a link criterion now raises

Who hits it: code that passes an unknown option to find_one() and then calls update() on a query with a link criterion. **Silent**

Old (2.2.0):

```python
await Note.find_one(Note.ref.n == 1, bogus=1).update({"$set": {"t": "z"}})
# the unknown option was ignored: no error, an UpdateResult came back
```

New (3.0):

```python
# QueryError names aggregate() (the read of the ids that comes first) for an option set on the query:
# the database does not take the argument 'bogus' of aggregate() (server code 40415)
# an option passed to update() itself still names update()
```

What to do: remove the unknown option, or update tests that match the old behavior.

### inspect_collection() of a child class no longer fails on neighbours' rows

Who hits it: code that calls inspect_collection() on a child class whose collection holds rows of other classes. **Silent**

Old (2.2.0):

```python
# a child read every row of the collection; a neighbour's row without the child's fields gave a false FAIL
```

New (3.0):

```python
# a child checks the rows of its own class and its children
# a root and a class with no family check every row as before
```

What to do: nothing; drop any filter you wrote to avoid the false FAIL.

### update() keeps a fetched link when the stored list changed

Who hits it: code that calls update() on a document with fetched links, while the stored list changed outside. **Silent**

Old (2.2.0):

```python
# the list in the object stayed as it was loaded; a change made outside (a new item) was not seen
```

New (3.0):

```python
# the list is the stored one: a fetched link or fetched list item stays fetched when the stored row points to the same document
# a new item comes as an unfetched Link
```

What to do: do not rely on the list in the object staying as it was loaded after update().

### BsonBinary reads and writes JSON as base64

Who hits it: a model with a BsonBinary field that is dumped to JSON or validated from JSON.

Old (2.2.0):

```python
model.model_dump_json()  # serialization error for bytes that are not UTF-8; empty JSON schema; base64 text not accepted
```

New (3.0):

```python
# JSON: standard base64 text; base64 text is decoded strictly (validate=True) in both modes;
#   non-base64, line-wrapped, or URL-safe text is refused with error type "binary_needs_base64"
# JSON schema is a string with format "base64"
# python-mode dump keeps bson.Binary; a valid base64 str such as "abcd" is decoded
```

What to do: send base64 text for BsonBinary in JSON; check str values that look like base64.

### Cached read with fetch_links=True is cleared when the linked collection is written

Who hits it: a use_cache model with links, read with fetch_links=True. **Silent**

Old (2.2.0):

```python
# the cache showed the old linked document after a write to the link's collection, until the entry expired
```

New (3.0):

```python
# links of the model count as dependencies (also links in lists, back links, links of linked classes)
```

What to do: nothing; no new setting.

### Objects after an insert_many that stopped half way

Who hits it: code that reads id, revision_id or the state of the objects after a BulkWriteError from insert_many. **Silent**

Old (2.2.0):

```python
# insert_many dumped each document to a dict and never touched the objects
# after success or failure: id stayed None, no state baseline, revision_id unchanged
```

New (3.0):

```python
# objects of the rows that were written: id set, beanie_state.revision_id is the stored one, baseline taken (save_changes() and rollback() work)
# objects of refused rows and of rows an ordered write never sent: keep the id Beanie gave them, not saved, old beanie_state.revision_id back
# a second insert() writes with the same id
```

What to do: do not rely on objects being unchanged after a failed insert_many; see docs/odm/insert.md.

### A write that finds no row says why; error classes change

Who hits it: code that retries or catches errors of save(), replace(), update() on a missing or soft deleted row.

Old (2.2.0):

```python
# replace() of a missing row with use_revision: RevisionIdWasChanged with no text; otherwise DocumentNotFound or ReplaceError
# soft deleted row (DocumentWithSoftDelete): save() raised pymongo DuplicateKeyError, update() and save_changes() (with use_state_management on) raised AttributeError ('NoneType' object has no attribute '__dict__'), replace() raised DocumentNotFound; with use_revision (and use_state_management for save_changes) all four raised RevisionIdWasChanged. Nothing was written
# Product.update() on a missing row: AttributeError ('NoneType' object has no attribute '__dict__')
```

New (3.0):

```python
# soft deleted row: DocumentNotFoundError with a text and a hint to call restore() (or pass with_deleted=True), also with use_revision
# missing row: DocumentNotFoundError, also for replace() with use_revision
# other revision: RevisionConflictError (RevisionIdWasChanged is its old, deprecated name) with a text and a hint
# Product.update() on a missing row: DocumentNotFoundError
```

What to do: catch DocumentNotFoundError for a deleted or missing row (a retry cannot work); old RevisionIdWasChanged handlers keep working, but rename them to RevisionConflictError.

### Exact $and order in the filter sent by find()

Who hits it: tests that compare the exact filter dict that find() sends to MongoDB.

Old (2.2.0):

```python
# find() sends a filter whose $and parts are in the old order and nesting
```

New (3.0):

```python
# the rows that find() reads are the same; the filter has the same meaning,
# but the order and nesting of its $and parts can differ
```

What to do: compare filters by meaning, not by exact dict.

### Absent back links are None or []

Who hits it: code that builds a document with a back link field not given, or reads a row from the database without fetching links. **Silent**

Old (2.2.0):

```python
# list[BackLink[Item]] = Field(default_factory=list) or Optional[...] = None, not given:
# the field held [BackLink(Item)], the placeholder
```

New (3.0):

```python
# a back link field not given: None when optional, [] when a list, an empty BackLink when a required single one
# a field with its own default keeps it; a field with no default holds the placeholder as before
# the dict you give is not changed
```

What to do: test for [] or None, or load with fetch_links=True.

### A nested dict that lost a key is written whole

Who hits it: code that deletes a key of a nested dict and calls save_changes(). **Silent**

Old (2.2.0):

```python
# save_changes() and beanie_state.changes() wrote only the dotted names of the keys that were left,
# so the removed key stayed in the stored document
```

New (3.0):

```python
# a key removed from a nested dict is named as None at its dotted path: {"data.b": None}
# also in the default mode; the write sends the whole new dict {"a": 1}
```

What to do: nothing; remove any workaround that wrote the dict by hand.

### Errors of the MongoDB driver come as a BeanieError

Who hits it: code that tests type(error) of a driver error, or reads error attributes.

Old (2.2.0):

```python
try:
    await Product.find_one(Product.n == 1)  # server down
except pymongo.errors.ServerSelectionTimeoutError:
    ...  # the raw driver error
```

New (3.0):

```python
except pymongo.errors.ServerSelectionTimeoutError: ...   # still works
except beanie.exceptions.ExternalError: ...              # catches it too
# error.__cause__ is the driver error; type(error) is not a pymongo class any more
# error.code is still the number the driver gives (for example 11000)
```

What to do: keep your except clauses; change code that tests type(error) of a driver class. Every public pymongo and bson error class is wrapped.

### Write of an int over 64 bits raises OverflowDriverError

Who hits it: code that writes a Python int larger than 8 bytes and catches OverflowError.

Old (2.2.0):

```python
try:
    await Counter(big=2**70).insert()
except OverflowError as error:
    print(error)               # MongoDB can only handle up to 8-byte ints
```

New (3.0):

```python
except OverflowError as error:   # still caught: OverflowDriverError is an OverflowError and an ExternalError
    print(error)                 # integer overflow
    print(error.beanie_code)     # integer_overflow
```

What to do: do not test type(error) is OverflowError and do not read the driver text; `except OverflowError` keeps working.

### Stale save() has the duplicate key error as cause

Who hits it: code that reads the cause or prints the full traceback of a stale save().

Old (2.2.0):

```python
try:
    await stale.save()
except RevisionIdWasChanged as error:
    assert error.__cause__ is None
```

New (3.0):

```python
except RevisionIdWasChanged as error:   # the same class as RevisionConflictError (RevisionIdWasChanged is its deprecated alias): the old except works
    assert isinstance(error.__cause__, DuplicateKeyError)   # pymongo.errors.DuplicateKeyError (the cause is Beanie's DuplicateKeyDriverError, a subclass of it and an ExternalError)
```

What to do: nothing for the except clause; read error.__cause__ for the driver detail.

### insert_many takes the saved state of every written document

Who hits it: code with use_state_management that calls save_changes() or reads is_changed after insert_many. **Silent**

Old (2.2.0):

```python
await Product.insert_many(items)
items[
    0
].is_changed  # StateNotSaved: No state was saved; save_changes() raised the same
```

New (3.0):

```python
await Product.insert_many(items)
items[
    0
].is_changed  # False (one snapshot per document after the write, before the after hooks)
# a failed write leaves no state; with a bulk_writer the state is taken at commit()
```

What to do: nothing; save_changes() and is_changed now work after insert_many. Remove any workaround that read each document again after insert_many.

### Error of an unordered BulkWriter is BulkWriteDriverError with a fixed text

Who hits it: code that reads details or the text of the error of BulkWriter.commit() with ordered=False.

Old (2.2.0):

```python
# queue upsert, insert, duplicate insert, upsert; commit with ordered=False
# pymongo BulkWriteError, details nInserted 1, nUpserted 2, upserted has both ids
```

New (3.0):

```python
# BulkWriteDriverError (inherits the pymongo class), text:
#   "bulk write failed (code 65). Applied collections: none. Partly applied: <collection name>. Not applied: none. Rows so far: 1 inserted, 2 upserted."
# details nInserted 1, nUpserted 2, and upserted lists the ids of the batches that were sent
```

What to do: catch pymongo.errors.BulkWriteError (the new class inherits it) or beanie.exceptions.ExternalError; the new class itself is not importable from beanie.exceptions. Read the counts from details, not from the text.

### init_beanie with the server down: ServerSelectionTimeoutDriverError

Who hits it: code that catches the timeout of init_beanie when the server is down.

Old (2.2.0):

```python
# pymongo ServerSelectionTimeoutError
```

New (3.0):

```python
# ServerSelectionTimeoutDriverError: still a pymongo ServerSelectionTimeoutError, and now an ExternalError
```

What to do: nothing; old except clauses still catch it.

### StoredDataError for a stored row that does not fit the model

Who hits it: code that catches pydantic.ValidationError around reads of rows that do not fit the model.

Old (2.2.0):

```python
# model P with price: int, stored row {"price": "abc"}
# find().to_list(), find_one(), get(id), find_all().to_list() raise pydantic.ValidationError
```

New (3.0):

```python
# StoredDataError (a StateError and a BeanieError, not a ValidationError)
# "a stored row of P (collection 'a4_stored', _id ObjectId('...')) does not fit the model: price (int_parsing)."
# beanie_code "stored_data_invalid"; the pydantic error is error.__cause__
# error.collection, error.document_id and error.field say where; no field values are in the message
# P(price="abc") still raises pydantic.ValidationError
```

What to do: replace `except pydantic.ValidationError` around reads with `except StoredDataError`; the cause can print the stored value, so do not log it.

### update() of a document that is not saved

Who hits it: code that calls update() on a document that was never inserted and catches AttributeError.

Old (2.2.0):

```python
doc = Product(name="x")
await doc.update(...)   # AttributeError
```

New (3.0):

```python
await doc.update(...)   # DocumentNotFoundError
```

What to do: catch DocumentNotFoundError, or insert the document first.

### Smaller checks on id, delete, get and fetch_all_links

Who hits it: code that relies on the old quiet results of these calls.

Old (2.2.0):

```python
self.id  # None in a before-insert hook
await Doc.get("bad")  # ValidationError
await doc.delete()  # document without an id: returns a DeleteResult
await (
    soft_deleted.fetch_all_links()
)  # soft deleted document read again: does nothing
```

New (3.0):

```python
self.id  # an ObjectId in a before-insert hook
await Doc.get("bad")  # QueryError
await doc.delete()  # document without an id: DocumentNotSavedError
await soft_deleted.fetch_all_links()  # DocumentNotFoundError for a soft deleted document read again (not raised when no link field needs a fetch)
```

What to do: update the except clauses and any test of `self.id is None`.

### Second commit and empty commit of a BulkWriter, writer.operations

Who hits it: code that commits one BulkWriter twice, tests the result of commit() for None, or appends to writer.operations.

Old (2.2.0):

```python
await (
    writer.commit()
)  # second commit of the same writer: BulkWriteError (duplicate key)
result = await empty.commit()  # None
writer.operations.append(op)  # a list
```

New (3.0):

```python
await writer.commit()          # second commit: an empty WriterResult
result = await empty.commit()  # a WriterResult, not None
writer.operations              # a read-only queue object: no append
```

What to do: replace `if result is None` with a test of the WriterResult, and queue operations through document and query write methods with `bulk_writer=writer`.

### Writes with a BulkWriter happen at commit()

Who hits it: code that reads the id or the linked rows right after a write that goes through a BulkWriter, or that passes a session to insert_one with a writer.

Old (2.2.0):

```python
await Doc.insert_one(
    doc, bulk_writer=writer
)  # doc.id is None right after the call
await doc.delete(
    link_rule=DeleteRules.DELETE_LINKS, bulk_writer=writer
)  # linked row removed at once
await doc.save(
    link_rule=WriteRules.WRITE, bulk_writer=writer
)  # linked document written at once
await Doc.insert_one(
    doc, bulk_writer=writer, session=s
)  # session ignored; Insert hook not run
```

New (3.0):

```python
# doc.id is set at once (also after insert_many, which has no 2.2.0 form with a writer)
# the linked row is removed and the linked document is written only at commit()
# insert_one with bulk_writer and session: NotSupportedError
# the Insert hook runs once per object in insert_many and in insert_one with a writer
```

What to do: read the linked rows after commit(), and do not pass a session to a write with a writer.

### A dict that lost a key, and the state after sync()

Who hits it: code that reads get_changes() or is_changed after a key is removed from a dict field or after sync(). **Silent**

Old (2.2.0):

```python
doc.data = {"a": 1}   # the key b was removed
doc.get_changes()     # {"data.a": 1}; the stored key b stays
await doc.sync()
doc.is_changed        # True, and get_changes() == {"i": 100}
```

New (3.0):

```python
doc.get_changes()     # {"data.b": None}; the stored dict is {"a": 1}
await doc.refresh()   # sync() still works but is deprecated
doc.is_changed        # False, and get_changes() == {}
```

What to do: do not rely on the old partial change keys; the whole dict is written.

### bytearray and datetime.time are stored

Who hits it: models with a bytearray or datetime.time field. **Silent**

Old (2.2.0):

```python
Doc(data=bytearray(b"ab"))        # stored as [97, 98]
Doc(at=datetime.time(9, 30))      # ValueError
```

New (3.0):

```python
Doc(data=bytearray(b"ab"))        # stored as Binary b"ab"
Doc(at=datetime.time(9, 30))      # stored as "09:30:00"
```

What to do: convert existing rows that hold [97, 98]; Beanie does not convert them. A `bytearray` field needs `model_config = {"arbitrary_types_allowed": True}` on both versions (pydantic has no schema for it), or a field typed `Any`.

### A value nested 1000 deep

Who hits it: code that catches RecursionError around a write of a very deep value.

Old (2.2.0):

```python
await Doc(data=deep).insert()   # RecursionError
```

New (3.0):

```python
await Doc(
    data=deep
).insert()  # NestingTooDeepError (still a RecursionError)
```

What to do: nothing; the old except clause still catches it.

### Enum with a Decimal value, 40 digit Decimal, keys 1 and "1"

Who hits it: models that hold an Enum member with a Decimal value, a Decimal with many digits, or a dict with the keys 1 and "1".

Old (2.2.0):

```python
Doc(kind=Color.RED)  # Enum member with a Decimal value: InvalidDocument
Doc(price=Decimal("1" * 40))  # decimal.Inexact
Doc(m={1: "a", "1": "b"})  # the last key wins silently
```

New (3.0):

```python
Doc(kind=Color.RED)        # written
Doc(price=Decimal("1" * 40))   # ModelError
Doc(m={1: "a", "1": "b"})  # ModelError
```

What to do: reduce the Decimal digits, and use one kind of key in a dict.

### aggregate() of a find with a limit

Who hits it: code that calls find().limit(n).aggregate([...]). **Silent**

Old (2.2.0):

```python
await (
    Doc.find()
    .limit(3)
    .aggregate([{"$group": {"_id": None, "s": {"$sum": "$n"}}}])
    .to_list()
)
# over 5 rows the sum covered all 5 rows (the limit was ignored)
```

New (3.0):

```python
# the limit is applied: the sum covers the 3 limited rows
```

What to do: check the totals that were computed with a limit; they change.

### replace_many with the same document twice

Who hits it: code that passes the same document two times to replace_many.

Old (2.2.0):

```python
await Doc.replace_many([doc, doc])   # ReplaceError "not exist"
```

New (3.0):

```python
await Doc.replace_many([doc, doc])   # ReplaceError "is in the list twice"
```

What to do: pass each document once.

### distinct() on a child class and on the root class

Who hits it: code that calls distinct() on a class of a family. **Silent**

Old (2.2.0):

```python
await Kid.distinct("n")    # [1, 42]: includes root class rows
await Root.distinct("n")   # all rows, including the children
await Kid.distinct("n", with_children=True)   # OperationFailure
```

New (3.0):

```python
await Kid.distinct("n")    # [42]: only Kid rows
await Root.distinct("n")   # only Root rows
await Root.distinct("n", with_children=True)   # all rows
```

What to do: add with_children=True where the other rows are wanted.

### init_beanie with a model path that cannot be resolved

Who hits it: init_beanie with a string path in document_models whose module or class is missing.

Old (2.2.0):

```python
try:
    await init_beanie(db, document_models=["no.such.User"])
except ModuleNotFoundError:
    ...  # a missing class gave AttributeError, a path without a dot gave ValueError
```

New (3.0):

```python
try:
    await init_beanie(db, document_models=["no.such.User"])
except InitError as error:
    print(
        error.beanie_hint
    )  # the import error is error.__cause__ only for a missing module
```

What to do: catch InitError. add_database() (new in 3.0) resolves paths the same way.

### Wrong stored values in a family row or a special field

Who hits it: code that catches TypeError or re.error around reads of data that may hold wrong values.

Old (2.2.0):

```python
try:
    await Vehicle.find().to_list()  # a row has "_class_id": ["a"]
except TypeError:
    ...
# a stored PCRE regex in a Pattern field: raw re.error; non-bytes in a BsonBinary field: raw TypeError
```

New (3.0):

```python
try:
    await Vehicle.find().to_list()
except UnknownClassValueError as error:   # a StateError
    print(error.beanie_hint)
# the other two: StoredDataError (a StateError) with a hint
```

What to do: change the except clauses to the Beanie errors (StoredDataError for the regex and the binary field).

### View name clash at init

Who hits it: two View classes with the same view name and a different source or pipeline given to init_beanie. Two views with the same name, source and pipeline are accepted, as in 2.2.0.

Old (2.2.0):

```python
try:
    await init_beanie(
        db, document_models=[Order, OrderView, OrderView2]
    )  # both views named "orders_view"
except pymongo.errors.OperationFailure:
    ...  # "Namespace already exists" or "View cycle detected", after some work was done
```

New (3.0):

```python
except InitError as error:
    print(error.beanie_hint)   # names both classes; raised before the database is touched
```

What to do: update the except clauses, and give each view its own name.

### sync(merge_strategy=local) raises ApplyChangesError

Who hits it: code that calls sync (now refresh) with the local merge strategy and catches ValueError.

Old (2.2.0):

```python
try:
    await doc.sync(merge_strategy=MergeStrategy.local)
except ValueError:
    ...  # also a pydantic ValidationError ("Field is frozen" for a frozen field, "Instance is frozen" for a frozen model)
```

New (3.0):

```python
try:
    await doc.refresh(
        merge_strategy=MergeStrategy.LOCAL
    )  # sync() still works but is deprecated
except ApplyChangesError as error:  # a StateError, not a ValueError
    error.__cause__  # the original error of the local change (a ValidationError for a frozen field, an AttributeError for a path whose stored value is None); the document is not touched
```

What to do: change the except clause. `ApplyChangesError` wraps the failure of a local change only. A model that is frozen as a whole still raises the pydantic `ValidationError` from the merge, as in 2.2.0, so an old `except ValueError` still catches it. An invalid strategy, or state management that is off, raises `UpdateError`, which is still a `ValueError`.

### Optional single back link with no match is None after fetch_link

Who hits it: code that reads an Optional single back link after fetch_link when nothing points back. **Silent**

Old (2.2.0):

```python
await owner.fetch_link(Owner.pet_opt)
owner.pet_opt  # a BackLink placeholder object (truthy); .fetch() was needed to learn there is nothing
```

New (3.0):

```python
owner.pet_opt  # None (Optional[BackLink[T]], nothing points back)
owner.pet_req  # a required single back link keeps the placeholder BackLink, as in 2.2.0
```

What to do: test the field for None instead of calling .fetch().

### Unknown driver argument is a QueryError

Who hits it: code that passes a wrong keyword to find, find_one, insert_many, delete or update and catches TypeError.

Old (2.2.0):

```python
await Product.find(..., foo=1).to_list()  # bare TypeError from the driver
# the same for find_one, insert_many, find().delete(foo=1), find().update(..., foo=1)
```

New (3.0):

```python
# QueryError "the driver does not take the argument 'foo' of find(): ..."
# delete(foo=1) and update(foo=1) raise QueryError at the await, not at the call
# doc.insert(foo=1) is still a plain TypeError
```

What to do: change `except TypeError` to `except QueryError`, or remove the wrong argument.

### Lists of links are LinkList and BackLinkList

Who hits it: code that checks the exact type of a list of links, or expects a fetched list to hold only documents.

Old (2.2.0):

```python
type(doc.links) is list   # a plain list, no status
```

New (3.0):

```python
from beanie.fields import LinkList, BackLinkList, LinkStatus

doc.links.status  # NOT_FETCHED, PARTIAL or FETCHED; also doc.links.fetched_count
isinstance(
    doc.links, list
)  # still True; == a plain list still holds; type(x) is list is False
```

What to do: test for Link items or read .status instead of assuming documents.

### Write with find options that make no sense, and limit before update

Who hits it: code that passes ignore_cache or max_time_ms to find and then updates, or writes q.limit(2) alone, or uses sort, skip or limit before update. **Silent** for sort, skip and limit before update.

Old (2.2.0):

```python
await Doc.find(ignore_cache=True).update(...)  # ok
q.limit(2)  # q itself was limited
await Doc.find().sort("n").skip(2).limit(2).update(...)  # changed 6 of 6
await Doc.find_one(...).update(
    ..., response_type="typo"
)  # read as NEW_DOCUMENT
```

New (3.0):

```python
# ignore_cache= or max_time_ms= in an update: no error at find(), QueryError at update()
q = q.limit(2)  # a query is not changed by a step; use the new query
# the update above changes 2 of 6
# response_type="typo": UpdateError (find().update: "response_type is not for an update of many documents")
```

What to do: drop the read options from a write, and keep the query that a step returns.

### A dumped document with links has one shape

Who hits it: code that reads a link inside the result of model_dump(). **Silent**

Old (2.2.0):

```python
pet.model_dump()["owner"]        # the Link object itself
pet.model_dump(mode="json")      # {'id': ..., 'collection': ...}
```

New (3.0):

```python
pet.model_dump()["owner"]        # DBRef("owners", <id>), the database shape
pet.model_dump(mode="json")      # {'$ref': 'owners', '$id': '<id>'}
```

What to do: read the id and collection from the DBRef (.id, .collection) or from $id and $ref, not from a Link object.

### A migration with an output model in another collection writes its rows

Who hits it: a Forward.move migration whose output_document lives in a different collection than the input.

Old (2.2.0):

```python
async def move(self, input_document: OldNote, output_document: NewNote): ...


# NewNote is in the collection notes_new; the command stopped, exit 1:
# beanie.exceptions.ReplaceError: Some of the documents are not exist in the collection
# nothing was written to notes_new and the migration was not logged
```

New (3.0):

```python
# exit 0; notes_new holds [{'title': 'A'}, {'title': 'B'}] and the migration is logged
```

What to do: nothing; remove any workaround for the old error.

### The new migration file name starts with UTC time

Who hits it: code or scripts that read the time in a migration file name, or run new-migration twice with the same name in one second.

Old (2.2.0):

```
$ beanie new-migration -n add_things -p migrations    # at 19:55 local time (UTC-6)
20261208195530_add_things.py            # local time
# the same name twice in one second left ONE file: the second overwrote the first
```

New (3.0):

```
$ beanie migrations new -n add_things --out migrations   # at the same moment
20261209015536_add_things.py            # UTC
# the same name again in that second: "Error: the migration ... exists already, it was not touched", exit 1
```

What to do: nothing; existing files keep their names and the order by name stays right.

### The time in migrations_log is UTC

Who hits it: code that reads the time of an entry in migrations_log.

Old (2.2.0):

```python
# the entry of an applied migration got the LOCAL time of the machine written as if it were UTC
# 01:56 UTC on a machine at UTC-6 was stored as 2026-12-08 19:56:22
```

New (3.0):

```python
# the true UTC time: 2026-12-09 01:56:21
# the current entry is the newest one by _id: a log with two current entries (for example after an interrupted run) gave the first one found, usually the oldest, in 2.2.0, and the later migrations ran again; the clock plays no part
```

What to do: nothing; old entries keep their local-time values.

### With a transaction the data of a migration and its log entry commit together

Who hits it: a migration run with `use_transaction` (the default) when the write of the `migrations_log` entry fails. **Silent**

Old (2.2.0):

```python
# the migrated rows were written, the log write failed: the rows stayed and no log entry existed,
# so the next run applied the same migration again
```

New (3.0):

```python
# with use_transaction the rows and the log entry are one transaction: a failed log write rolls the rows back
```

A migration function that raises already rolled the rows back on 2.2.0, and still does; only the failed log write is new.

What to do: nothing; check a migration that was not idempotent and was run twice by this fault.

### The functions of a Forward class run in the order they are written

Who hits it: a migration file whose `Forward` class holds several migration functions. **Silent**

Old (2.2.0):

```python
class Forward:
    @free_fall_migration(document_models=[Note])
    async def b_first(self, session): ...
    @free_fall_migration(document_models=[Note])
    async def a_second(self, session): ...
# 2.2.0 sorted the functions by name: a_second ran before b_first
```

New (3.0):

```python
# the functions run in the order written: b_first, then a_second
```

What to do: if your migration depended on the sorted order, write the functions in the order you want them to run.

### An iterative migration converts soft deleted rows too

Who hits it: an iterative migration on a model with soft delete. **Silent**

Old (2.2.0):

```python
# a row with deleted_at set was not read by the migration, so it kept its old fields
```

New (3.0):

```python
# the marked row is converted too and stays deleted
```

What to do: nothing, unless a conversion must not run for deleted rows: skip them in the function with `if input_document.is_deleted(): return`.

# Reference by topic

## 1. Imports and modules

### The map and the warnings

The root `beanie` used to export many names. In 3.0 it keeps `Document`, `View`, `Database`, `init_beanie` and `InitResult`; every other public name has one home, the module of what it is. The old import still works and gives a `DeprecationWarning` that names the new import line, for example `beanie.Link is deprecated, use beanie.fields.Link. It will be removed in a future release.` The full list is on the page [Deprecated in 3.0](deprecated.md). The old imports are removed no earlier than three releases and three months after the first release that warns. The table the warnings read is `beanie/_renames.json` (for each old place: the new module, the new name and the version that made the change).

| Group | New module | Names (old import: `from beanie import NAME`) |
|---|---|---|
| field types, markers, link rules | `beanie.fields` | `PydanticObjectId`, `BeanieObjectId`, `Indexed`, `Link`, `BackLink`, `WriteRules`, `DeleteRules`, `DecimalAnnotation`, `BsonBinary` |
| hooks and their options | `beanie.actions` | `before_event`, `after_event`, `Insert`, `Replace`, `Save`, `SaveChanges`, `ValidateOnSave`, `Delete`, `Update`, `Before`, `After` |
| documents and state | `beanie.documents` | `MergeStrategy` |
| migrations | `beanie.migrations` | `iterative_migration`, `free_fall_migration` |
| classes for `Settings` | `beanie.settings` | `TimeSeriesConfig`, `Granularity` |
| call options | `beanie.queries` | `SortDirection`, `UpdateResponse` |
| bulk writes | `beanie.bulk` | `BulkWriter` |
| every exception | `beanie.exceptions` | `MergeConflictError` (the only error the 2.2.0 root exported) and every error of the batteries (see section 2) |

`DocumentWithSoftDelete` is removed (section 3). `Page` is in `beanie.queries`.

These names are new in 3.0, so they have no old import: `from beanie import NAME` is an `ImportError` with no warning. Import them from their new module: `Sensitive`, `StoredFile`, `FileRule`, `Embedded`, `Vector`, `VectorIndex`, `VectorFilter`, `VectorSearchScore`, `SearchIndex`, `SearchScore`, `AutoEmbedIndex`, `RankFusionScore` and `RankFusionDetails` from `beanie.fields`; `before_field_change` and `SkipActionsOn` from `beanie.actions`; `Frame` from `beanie.queries`; `add_database` from `beanie.database` (`Database` is exported from both `beanie` and `beanie.database`).

Deep imports of the implementation (`beanie._odm...`) are not public and have no old-name warning. The documented ones moved: `beanie._odm.cache` (`CacheRead`, `CacheBackend`) to `beanie.cache`, `beanie._odm.fields.IndexModelField` to `beanie.fields`, `beanie._odm.queries.frame.Frame` to `beanie.queries`, `beanie._odm.custom_types.DecimalAnnotation` to `beanie.fields`.

| Was | Now | What to do |
|---|---|---|
| implementation modules with public looking names (`beanie.platform.admin._browse`, `beanie.platform.access._hidden`, ...) | a module with a leading underscore is not public (`beanie.platform.admin._browse`); the names a package exports stay | import from the package root, not from a module inside it |
| `beanie.batteries.admin`, `beanie.batteries.mcp`, `beanie.batteries.cache` | `beanie.platform.admin`, `beanie.platform.mcp`, `beanie.cache` (the pip extras are unchanged); no shim | change the import; the 2.x line has no `beanie.batteries`, only code written against 3.0 pre-releases is hit |
| third-party packages that import from the root (for example `fastapi-users-db-beanie` does `from beanie import PydanticObjectId`) | work in 3.x with a `DeprecationWarning`; the package must change its import to `from beanie.fields import PydanticObjectId` | until the package is updated, silence the warning in your tests: `-W ignore::DeprecationWarning:fastapi_users_db_beanie` (with `filterwarnings = error` the import fails otherwise) |
| the queue package `beanie-batteries-queue` | `beanie.queue` in the main wheel | `from beanie.queue import Task, ScheduledTask, Queue, Worker, Runner, State, Priority, DependencyType`; see section 10 |

### Moving the imports

There is no command that rewrites imports: a tool that edits your source files can get a line wrong, and a guide with a warning at the place of the problem is safer. Every old import of this section and of the next ones keeps working in 3.x and says what to type instead:

- A name that moved or was renamed imports from the old place with a `DeprecationWarning`. The text names the new import line, for example `from beanie import Link` warns "beanie.Link is deprecated, use beanie.fields.Link. It will be removed in a future release.".
- A name that was removed raises an error that says why and what to use instead.

Run your tests with the warnings as errors, then change each line that fails:

```shell
python -W error::DeprecationWarning -m pytest
```

Where a name changed together with its place, the warning names both. The full table, name by name, is `beanie/_renames.json`.

### The deep paths of 2.x (`beanie.odm.*`)

Code written for 2.x often imports from the module where a class was defined, not from the root. The paths below still work in 3.x with a `DeprecationWarning` that names the new module. They are removed no earlier than three releases and three months after the first release that warns. Every old path is one small file; the warning is raised once per process when you import the module.

| Old import (`from OLD import NAME`) | New import | Names |
|---|---|---|
| `beanie.migrations.controllers.free_fall` | `beanie.migrations` | `free_fall_migration` |
| `beanie.migrations.controllers.iterative` | `beanie.migrations` | `iterative_migration` |
| `beanie.odm.actions` | `beanie.actions` | `ActionDirections`, `After`, `Before`, `Delete`, `EventTypes`, `Insert`, `Replace`, `Save`, `SaveChanges`, `Update`, `ValidateOnSave`, `after_event`, `before_event`, `register_action` |
| `beanie.odm.bulk` | `beanie.bulk` | `BulkWriter` |
| `beanie.odm.custom_types` | `beanie.fields` | `DecimalAnnotation` |
| `beanie.odm.custom_types.bson.binary` | `beanie.fields` | `BsonBinary` |
| `beanie.odm.custom_types.decimal` | `beanie.fields` | `DecimalAnnotation` |
| `beanie.odm.documents` | `beanie` | `Document` |
| `beanie.odm.documents` | `beanie.documents` | `MergeStrategy` |
| `beanie.odm.enums` | `beanie.queries` | `SortDirection` |
| `beanie.odm.fields` | `beanie.fields` | `BackLink`, `BeanieObjectId`, `DeleteRules`, `IndexModelField`, `Indexed`, `Link`, `PydanticObjectId`, `WriteRules` |
| `beanie.odm.operators.find.array` | `beanie.operators` | `All`, `ElemMatch`, `Size` |
| `beanie.odm.operators.find.bitwise` | `beanie.operators` | `BitsAllClear`, `BitsAllSet`, `BitsAnyClear`, `BitsAnySet` |
| `beanie.odm.operators.find.comparison` | `beanie.operators` | `Eq`, `GT`, `GTE`, `In`, `LT`, `LTE`, `NE`, `NotIn` |
| `beanie.odm.operators.find.element` | `beanie.operators` | `Exists`, `Type` |
| `beanie.odm.operators.find.evaluation` | `beanie.operators` | `Expr`, `JsonSchema`, `Mod`, `RegEx`, `Text` |
| `beanie.odm.operators.find.geospatial` | `beanie.operators` | `Box`, `GeoIntersects`, `GeoWithin`, `GeoWithinTypes`, `Near`, `NearSphere` |
| `beanie.odm.operators.find.logical` | `beanie.operators` | `And`, `Nor`, `Not`, `Or` |
| `beanie.odm.operators.update.array` | `beanie.operators` | `AddToSet`, `Pop`, `Pull`, `PullAll`, `Push` |
| `beanie.odm.operators.update.bitwise` | `beanie.operators` | `Bit` |
| `beanie.odm.operators.update.general` | `beanie.operators` | `CurrentDate`, `Inc`, `Max`, `Min`, `Mul`, `Rename`, `Set`, `SetOnInsert`, `Unset` |
| `beanie.odm.queries.aggregation` | `beanie.queries` | `AggregationQuery` |
| `beanie.odm.queries.delete` | `beanie.queries` | `DeleteMany`, `DeleteOne` |
| `beanie.odm.queries.find` | `beanie.queries` | `FindMany`, `FindOne` |
| `beanie.odm.queries.update` | `beanie.queries` | `UpdateMany`, `UpdateOne`, `UpdateResponse` |
| `beanie.odm.settings.timeseries` | `beanie.settings` | `Granularity`, `TimeSeriesConfig` |
| `beanie.odm.utils.init` | `beanie` | `init_beanie` |
| `beanie.odm.utils.update_merge` | `beanie.exceptions` | `MergeConflictError` |
| `beanie.odm.views` | `beanie` | `View` |

The other modules under `beanie.odm` (`utils`, `interfaces`, `registry`, the base classes of the operators and the like) were never documented in 2.x. They have no shim (their implementation moved to the private `beanie._odm`, while `beanie.odm` stays as a shim package for the modules in the table above). If you import an unshimmed submodule, the import fails with `ModuleNotFoundError`; use the public name from the table above or from section 6.

The eight query classes that a query call returns (`FindMany`, `FindOne`, `UpdateMany`, `UpdateOne`, `ReplaceOne`, `DeleteMany`, `DeleteOne`, `AggregationQuery`) are public in `beanie.queries`: `from beanie.queries import FindMany`. They were in the deep path `beanie.odm.queries...`: change the import. The old paths `beanie.odm.queries.find`, `.update`, `.delete` and `.aggregation` still work: they give the same classes as `beanie.queries` and a `DeprecationWarning` that names the new import. The base classes (`FindQuery`, `UpdateQuery`, `DeleteQuery`) stay private. Three names are removed and fail with a hint that says what to use, never with a bare `AttributeError`: `from beanie import DocumentWithSoftDelete` raises `RemovedNameError` (an `ImportError`; use `Settings.use_soft_delete = True`, section 3); `lazy_parse=` in a `find` call raises `QueryError` (use `projection_model`, see the page on reading large documents); `skip_sync=` in `update`, `set`, `inc` and `current_date` raises `UsageError` (remove the argument).

### Internal names of Beanie 2 that are gone

These modules were not public API in 2.x (only documented names get a shim, and the shims are in the map above). They moved to private `_odm` modules, or the helper no longer exists. There is no shim and no replacement; `ModuleNotFoundError` or `ImportError` is the answer.

| Old module | Names | What happened |
|---|---|---|
| `beanie.odm.queries.cursor` | `BaseCursorQuery` | query base class, private; no replacement. The public query classes are in `beanie.queries` |
| `beanie.odm.queries.delete` | `DeleteQuery` | query base class, private; no replacement. The public query classes are in `beanie.queries` |
| `beanie.odm.queries.find` | `FindQuery` | query base class, private; no replacement. The public query classes are in `beanie.queries` |
| `beanie.odm.queries.update` | `UpdateQuery` | query base class, private; no replacement. The public query classes are in `beanie.queries` |
| `beanie.odm.operators` | `BaseOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.find` | `BaseFindOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.find.array` | `BaseFindArrayOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.find.bitwise` | `BaseFindBitwiseOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.find.comparison` | `BaseFindComparisonOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.find.element` | `BaseFindElementOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.find.evaluation` | `BaseFindEvaluationOperator`, `Where` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.find.geospatial` | `BaseFindGeospatialOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.find.logical` | `BaseFindLogicalOperator`, `LogicalOperatorForListOfExpressions` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.update` | `BaseUpdateOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.update.array` | `BaseUpdateArrayOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.update.bitwise` | `BaseUpdateBitwiseOperator` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.operators.update.general` | `BaseUpdateGeneralOperator`, `SetRevisionId` | operator base class, private; no replacement. The operators are in `beanie.operators`; `SetRevisionId` is removed (Beanie writes the revision of every write itself and refuses an update that sets the key by hand) |
| `beanie.operators` | `Where` | operator base class, private; no replacement. The operators are in `beanie.operators` |
| `beanie.odm.settings.base` | `ItemSettings` | settings class, private; write the nested `class Settings` of the model, no replacement |
| `beanie.odm.settings.document` | `DocumentSettings` | settings class, private; write the nested `class Settings` of the model, no replacement |
| `beanie.odm.settings.union_doc` | `UnionDocSettings` | settings class, private; write the nested `class Settings` of the model, no replacement |
| `beanie.odm.settings.view` | `ViewSettings` | settings class, private; write the nested `class Settings` of the model, no replacement |
| `beanie.odm.cache` | `CachedItem`, `LRUCache` | helper of the cache, private or gone, no replacement; `LRUCache` is public again: `from beanie.cache import LRUCache` (it is also the default cache backend) |
| `beanie.odm.documents` | `document_alias_generator`, `json_schema_extra` | helper of the registry, cache, inspection or fields; private or gone, no replacement |
| `beanie.odm.enums` | `InspectionStatuses` | helper of the registry, cache, inspection or fields; private or gone, no replacement |
| `beanie.odm.fields` | `FieldResolution`, `IndexedAnnotation`, `LinkInfo`, `LinkTypes` | helper of the registry, cache, inspection or fields; private or gone, no replacement |
| `beanie.odm.models` | `InspectionError`, `InspectionResult` | helper of the registry, cache, inspection or fields; private or gone, no replacement |
| `beanie.odm.registry` | `DocsRegistry` | helper of the registry, cache, inspection or fields; private or gone, no replacement |
| `beanie.odm.actions` | `ActionRegistry`, `wrap_with_actions` | `ActionRegistry` and `wrap_with_actions` are internal with no replacement |
| `beanie.odm.interfaces.aggregate` | `AggregateInterface` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.interfaces.aggregation_methods` | `AggregateMethods` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.interfaces.clone` | `CloneInterface` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.interfaces.detector` | `DetectionInterface`, `ModelType` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.interfaces.find` | `FindInterface` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.interfaces.getters` | `OtherGettersInterface` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.interfaces.inheritance` | `InheritanceInterface` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.interfaces.session` | `SessionMethods` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.interfaces.setters` | `SettersInterface` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.interfaces.update` | `UpdateMethods` | mixin class, gone: `Document` has its methods; remove the base, no replacement |
| `beanie.odm.utils.dump` | `filter_none`, `get_dict`, `get_nulls`, `get_top_level_nones` | helper, private or gone; no replacement |
| `beanie.odm.utils.encoder` | `Encoder` | helper, private or gone; no replacement |
| `beanie.odm.utils.find` | `construct_lookup_queries`, `construct_query`, `split_text_query` | helper, private or gone; no replacement |
| `beanie.odm.utils.init` | `Initializer`, `Output` | helper, private or gone; no replacement |
| `beanie.odm.utils.parsing` | `apply_changes`, `merge_models`, `parse_obj`, `save_state` | helper, private or gone; no replacement |
| `beanie.odm.utils.projection` | `get_projection` | helper, private or gone; no replacement |
| `beanie.odm.utils.pydantic` | `get_config_value`, `get_extra_field_info`, `get_field_type`, `get_model_dump`, `get_model_fields`, `parse_model`, `parse_object_as` | helper, private or gone; no replacement |
| `beanie.odm.utils.relations` | `convert_ids`, `resolve_query_paths` | helper, private or gone; no replacement |
| `beanie.odm.utils.self_validation` | `validate_self_before` | helper, private or gone; no replacement |
| `beanie.odm.utils.state` | `check_if_previous_state_saved`, `check_if_state_saved`, `previous_saved_state_needed`, `save_state_after`, `saved_state_needed` | helper, private or gone; no replacement |
| `beanie.odm.utils.typing` | `extract_id_class`, `get_index_attributes`, `is_generic_alias` | helper, private or gone; no replacement |
| `beanie.odm.utils.update_merge` | `merge_update_expressions` | helper, private or gone; no replacement |
| `beanie.migrations.controllers.base` | `BaseMigrationController` | migration runner internal, private or gone, no replacement; write a migration with `iterative_migration` or `free_fall_migration` |
| `beanie.migrations.controllers.iterative` | `DummyOutput` | migration runner internal, private or gone, no replacement; write a migration with `iterative_migration` or `free_fall_migration` |
| `beanie.migrations.database` | `DBHandler` | migration runner internal, private or gone, no replacement; write a migration with `iterative_migration` or `free_fall_migration` |
| `beanie.migrations.models` | `MigrationLog`, `ParsedMigrations`, `RunningDirections`, `RunningMode` | migration runner internal, private or gone, no replacement; write a migration with `iterative_migration` or `free_fall_migration`; `RunningDirections` is public again: `from beanie.migrations import RunningDirections` |
| `beanie.migrations.runner` | `MigrationNode` | migration runner internal, private or gone, no replacement; write a migration with `iterative_migration` or `free_fall_migration` |
| `beanie.migrations.template` | `Backward`, `Forward` | migration runner internal, private or gone, no replacement; write a migration with `iterative_migration` or `free_fall_migration` |
| `beanie.migrations.utils` | `update_dict` | migration runner internal, private or gone, no replacement; write a migration with `iterative_migration` or `free_fall_migration` |

See the entries: [beanie migrate and beanie new-migration](#beanie-migrate-and-beanie-new-migration), [Internal modules of Beanie 2](#internal-modules-of-beanie-2), [DBHandler and the helper modules of the runner are gone](#dbhandler-and-the-helper-modules-of-the-runner-are-gone), [ActionConflictResolution and Settings.action_conflict_resolution](#actionconflictresolution-and-settingsaction_conflict_resolution), [ExpressionField is FieldRef](#expressionfield-is-fieldref), [DocumentWithSoftDelete and find_many_in_all](#documentwithsoftdelete-and-find_many_in_all).

## 2. Errors

All errors of Beanie, of the core and of every battery, are imported from `beanie.exceptions` (a package with a module for each area, the public names re-exported). The root `beanie` and the roots of the batteries do not export errors any more: these names are new in 3.0 (2.2.0 had a `beanie.exceptions` module with 19 older names only), so `import beanie; beanie.BeanieError` is an `AttributeError`, and `from beanie import BeanieError` an `ImportError`, in 2.2.0 and in 3.0; `beanie.auth` did not exist in 2.2.0. Import them from `beanie.exceptions`. `beanie.exceptions` never imports a battery; there is one base class, `BeanieError`.

### The family

| Was | Now | What to do |
|---|---|---|
| 27 exceptions that derived straight from `Exception`; plain `ValueError`, `RuntimeError`, `TypeError` raised inside the ODM | every Beanie error derives from `BeanieError` (also the access, query, introspection, admin and migrate-settings families); new typed errors (`MissingIdError`, `DocumentGoneError`, `QueryError`, `UpdateError`, `ModelError`, `InitError`, `SearchDefinitionError`) also derive from the builtin they replace | an old `except ValueError` or `except RuntimeError` keeps working; use `except BeanieError` for all |
| error names such as `DocumentNotFound`, `CollectionWasNotInitialized`, `ApplyChangesException`, `MigrationException`, `StateManagementIsTurnedOff`, `ViewWasNotInitialized` in a traceback or a log line | `DocumentNotFoundError`, `CollectionNotInitializedError`, `ApplyChangesError`, `MigrationError`, `StateManagementOffError`, `ViewNotInitializedError`; ten names of 2.2.0 still import with a `DeprecationWarning` that names the new class, and are the same classes (see table below and [Errors](../odm/errors.md#old-names)) | `except DocumentNotFound` and `isinstance` keep working while the name warns; change code that compares the class name as text (`type(e).__name__ == "DocumentNotFound"`, a log filter) |
| `Deprecation`, `DeprecatedError`, `UnionDocNotInited`, `UnionHasNoRegisteredDocs`, `DocWasNotRegisteredInUnionClass`, `WrongDocumentUpdateStrategy`, `DocumentAlreadyCreated`, `ViewHasNoSettings` | removed, no replacement: reading one raises `RemovedNameError` (an `ImportError`) that says so; `hasattr()` and `getattr(..., default)` raise it too, they do not give `False` or the default (see [Errors](../odm/errors.md)) | delete the import and the `except` clause; test a name with `try: from ... import X` / `except ImportError` |
| a pymongo error as it came (`DuplicateKeyError`, `OperationFailure`, `NetworkTimeout`, `ServerSelectionTimeoutError`) from a write, a read or an index creation | an error of a new class that is both `ExternalError` and the same pymongo class, with a short fixed text (`duplicate key (code 11000)`) in place of the text of the driver, and the same `code` and `details`; the original, with its full text, is `e.__cause__` (`str(e.__cause__)`) | `except DuplicateKeyError` and `isinstance` keep working; `except ExternalError` catches all; code that tests the exact class (`type(e) is DuplicateKeyError`) must change. The wrapper classes end with `DriverError` (for example `ClientBulkWriteDriverError`, `CursorNotFoundDriverError`, `ExecutionTimeoutDriverError`, `NetworkTimeoutDriverError`, `OperationFailureDriverError`) and are not imported from `beanie.exceptions` (catch the pymongo class or `ExternalError` instead); `except NetworkTimeout` and `isinstance` keep working, but a log filter or `type(e).__name__ == "NetworkTimeout"` sees the `...DriverError` name |
| `ValueError` that showed `repr(value)` for a value the encoder cannot store | `ModelError` ("Cannot encode a value of type X"), the value is never shown | `except ValueError` keeps working (the text starts the same) |
| `decimal.Inexact` for a `Decimal` that `Decimal128` cannot hold; a plain `RecursionError` for a cycle or nesting over 900 levels | `ModelError` (a `UsageError`, also `ValueError` and `TypeError`) with the original as `__cause__`; `NestingTooDeepError` (also a `RecursionError`) everywhere the depth is limited, also in the state snapshot and in `equals`, `differing`, `changes` | catch the Beanie errors; `except RecursionError` keeps working |

### Renamed 2.x exception classes

These ten 2.x exception names in `beanie.exceptions` still import with a `DeprecationWarning` and alias the new class directly:

| Old name (`beanie.exceptions`) | New name (`beanie.exceptions`) |
|---|---|
| `ApplyChangesException` | `ApplyChangesError` |
| `CollectionWasNotInitialized` | `CollectionNotInitializedError` |
| `DocumentNotFound` | `DocumentNotFoundError` |
| `DocumentWasNotSaved` | `DocumentNotSavedError` |
| `MigrationException` | `MigrationError` |
| `NotSupported` | `NotSupportedError` |
| `RevisionIdWasChanged` | `RevisionConflictError` |
| `StateManagementIsTurnedOff` | `StateManagementOffError` |
| `StateNotSaved` | `StateNotSavedError` |
| `ViewWasNotInitialized` | `ViewNotInitializedError` |

### New errors and clearer messages

| Was | Now | What to do |
|---|---|---|
| `insert_many`, `replace_many` with `None`, a dict or a document of another class: raw `AttributeError`, `ReplaceError` ("found 0"), or a silent write into the wrong collection | `QueryError` that names the position of the element and the expected class; a document of a subclass is accepted | fix the list |
| `update()` with `ignore_revision=True` that hits a duplicate key | the wrapped `DuplicateKeyError`, never `RevisionConflictError` (formerly `RevisionIdWasChanged`) | change the `except` |
| `Document.get(None)` returned `None` | raises `QueryError` at the call | check for `None` before calling `Document.get(document_id)` |
| `Document.update`, `set`, `inc`, `current_date` with `skip_sync=...`: a `DeprecationWarning` raised as an exception | the call fails at once with `UsageError` (a `BeanieError`) that names `skip_sync` | remove the argument; the document is always synced by an atomic operation |
| `Link` fields: raw `KeyError`, `TypeError`, `IndexError` or a silent wrong load | `ModelError` or a pydantic `ValidationError` located at the field (see section 6) | see section 6 |
| `init_beanie` problems: an `AttributeError`, a `KeyError` or silent acceptance | `InitError`, `ModelError`, `NotSupportedError` with the class, the field and a hint (see section 5) | see section 5 |
| `sync()` with a wrong `merge_strategy` (refused after the read with a plain `ValueError`) | `UpdateError` (also a `ValueError`) before any read; `sync(local)` without a saved state raises `StateNotSavedError` (was `DocumentWasNotSaved`) | change the `except` |
| `MigrationSettingsError`, `MigrationError`, `MigrationDefinitionError` for bad migration input | see section 9 | see section 9 |

See the entries: [delete() of an object that is not in the database](#delete-of-an-object-that-is-not-in-the-database), [Smaller checks on id, delete, get and fetch_all_links](#smaller-checks-on-id-delete-get-and-fetch_all_links), [fetch_link of an unknown name](#fetch_link-of-an-unknown-name), [replace_many([]) and insert_many([])](#replace_many-and-insert_many), [replace_many with the same document twice](#replace_many-with-the-same-document-twice), [update() of a document that is not saved](#update-of-a-document-that-is-not-saved), [A write that finds no row says why; error classes change](#a-write-that-finds-no-row-says-why-error-classes-change), [sort() with a wrong key](#sort-with-a-wrong-key), [Indexed(type, ...)](#indexedtype).

### Warnings

Warnings stay warnings (`UserWarning` subclasses are not `BeanieError`).

## 3. Soft delete

Soft delete is **a setting of the document**, not a base class, and one rule holds for find, delete and write.

| Was | Now | What to do |
|---|---|---|
| `restore()` and `is_deleted()` only on `DocumentWithSoftDelete` | `restore()` on a class without the setting raises an error derived from `BeanieError`; `is_deleted()` gives `False` there | nothing for soft delete classes |
| `Model.distinct("field")` read the whole collection | reads like `find_all()`: no soft deleted rows, only the own class (`with_children=True` adds the children) | for the whole collection use `Model.get_pymongo_collection().distinct(...)` |
| hard-deleting a document with `link_rule=DeleteRules.DELETE_LINKS` only marked linked soft delete documents | `delete(link_rule=DeleteRules.DELETE_LINKS, hard=True)` removes linked soft delete documents for good (including already-marked ones), like linked normal documents; with `bulk_writer=...` the whole cascade is queued and applied at `commit()` | **irreversible:** check cascades |
| `find_one`/`get` with `with_deleted=True` and `fetch_links=True` returned `None` for a marked document | find it, with its links | nothing |
| `fetch_links`, `find`, `find_one`, `get` fetched a soft deleted linked document even without `with_deleted` | keep the `Link` unfetched, like `fetch`; `with_deleted=True` shows the marked target | **silent:** code that read a marked linked document through `fetch_links` |

See the entries: [DocumentWithSoftDelete and find_many_in_all](#documentwithsoftdelete-and-find_many_in_all), [Soft delete changes: with_deleted, hard and find_many_in_all](#soft-delete-changes-with_deleted-hard-and-find_many_in_all), [Stored keys of the revision and the soft delete mark get an underscore](#stored-keys-of-the-revision-and-the-soft-delete-mark-get-an-underscore), [Soft delete delete() writes only the deleted mark](#soft-delete-delete-writes-only-the-deleted-mark), [Soft delete runs the Delete hook, not Save and Update](#soft-delete-runs-the-delete-hook-not-save-and-update), [A write that finds no row says why; error classes change](#a-write-that-finds-no-row-says-why-error-classes-change), [An iterative migration converts soft deleted rows too](#an-iterative-migration-converts-soft-deleted-rows-too).

## 4. Parameters and methods

Similar methods take the same parameters now, and hooks, the bulk writer and `sync()` follow written rules.

### Parameters that were aligned

| Was | Now | What to do |
|---|---|---|
| `sync`, `create`, `update`, `set`, `inc`, `current_date`, `replace_many`, `insert_many`, `update_all`, class-level `aggregate`, `sum`, `avg`, `max`, `min`, `find_all`, `all`, `count`, `inspect_collection` each took a different set of parameters | the missing parameters are added and passed through: `sync(session=)`; `create` takes what `insert` takes; `update`, `set`, `inc`, `current_date` take `skip_actions` and `skip_actions_on`; `replace_many` takes the parameters of `save` and any iterable (an empty list behaves like `insert_many([])`); `insert_many(bulk_writer=)`; `update_all(with_children=)`; `aggregate`, `sum`, `avg`, `max`, `min` take `with_children` and `pymongo_kwargs`; `find_all` and `all` take `fetch_links` and the nesting parameters by name; `count` takes `session`, `with_children` and `with_deleted`; `inspect_collection` takes `limit` | nothing breaks, the new parameters are additions; `replace_many([])` changes (see the entry) |
| `skip_actions` and `skip_actions_on` given together | one check for all methods: both together raise `QueryError` ("use one"); `skip_actions` applies to the owner only; `skip_actions_on` is `OWNER` or `OWNER_AND_LINKS` | give one of the two |
| optional parameters such as `fetch_links`, `ignore_cache`, `nesting_depth` | typed `bool \| None = None`: left out or `None` means "keep the setting"; `skip()`, `limit()`, `project()` take a required argument where `None` is a real value that clears (no skip, no limit, no projection) | one sentence in your own docs: an optional argument left out keeps the setting, a required argument given as `None` clears it |

### Hooks (actions)

| Was | Now | What to do |
|---|---|---|
| actions of one event ran sync first, async ones together with `gather`; the list was sorted by method name | all actions of one event run one by one in declaration order (parent class first); `before_event(..., parallel=True)` and `after_event(..., parallel=True)` let neighbouring async actions run together; when one hook of a parallel group fails the call waits for the whole group and then raises the first error | **silent** for hooks that relied on running together or on the alphabetical order: add `parallel=True` or reorder |
| `save()` also ran Update hooks, and other kinds | `save()` runs only the Save hooks, `save_changes()` only the SaveChanges hooks, Update hooks fire for `set()`, `inc()`, `current_date()`, and `update()` only; `save()` of a new document runs no Insert hook | **silent:** hang the code on the hook kind of the call you use; for Insert hooks call `insert()` |
| a hook that was a bound method, a `functools.partial` or a callable object was skipped silently | every hook that is not a coroutine function is called like a plain function | check that a hook you registered this way is meant to run |
| a function decorated with both `before_event` and `after_event` kept only the top mark | refused at decoration time with a Beanie error | write two functions |
| `save_changes()` had no `skip_actions_on` | takes it, like the other write calls | nothing |
| a new linked document written by a cascade ran Save and Update hooks | it runs only the Insert hooks, as a direct `insert()`; on `insert(WRITE)` an existing linked document runs none, on `save(WRITE)` it runs the Save hooks only (no Update hook), `replace(WRITE)` runs Replace, `delete(DELETE_LINKS)` runs Delete | hang the logic on the Insert hook too |
| `insert_many(..., link_rule=WRITE)` wrote the linked documents before a failing embedding | the embedding error is raised before any write | nothing |

### Write calls, ids and revisions

| Was | Now | What to do |
|---|---|---|
| `update()` with several operators of the same kind (two `Set`) applied only the last | all are merged field by field; the last wins on one field | nothing |
| `insert_many` left `id` empty; `insert_one(..., bulk_writer=w)` left it empty until `commit()`; before-insert hooks saw `self.id` as `None` | the `id` is created on the client before the hooks (ObjectId ids only); after a failed write the object keeps an id that is not in the database; the failed insert puts the old `revision_id` back | code that tests `obj.id is None` to see whether an object was written must change; before-insert hooks may read `self.id` |
| after a failed write without a writer, `revision_id` stayed the new one in memory | stays the old one | nothing |
| `find_one(...).replace_one(doc)` ignored the pymongo arguments without a bulk writer | `collation` and `hint` of the query and `upsert`, `collation`, `hint` of the call are passed in both cases; an option of the query that a write cannot take (`max_time_ms`) is a `QueryError` with a hint, an unknown argument of the call a `QueryError` | do not give read options to a `find_one` that you replace |
| an upsert (`on_insert`) queued on a bulk writer: the document was queued at once or dropped | refused with `UpdateError` before anything is queued | do the upsert without a writer |
| `Document.__init__` override: `Product(name="x")` before `init_beanie` raised `CollectionWasNotInitialized` at once | the object is created; the error comes at the first call that needs the collection or the settings (`insert`, `save`, `find_all`, `get_settings`, state snapshot); `model_dump`, `==`, `repr` work | code that relied on the early error must call `init_beanie` first |
| `sync()` read through the query cache; the strategy was checked after the read | `sync()` reads with `ignore_cache=True`; the arguments are checked before any read; `merge_strategy` takes `MergeStrategy` members only, a string such as `'local'` raises `UpdateError`; the link fields are refreshed from the database | nothing |
| `rollback()` put the encoded snapshot back with `setattr` (wrong names for aliases, a nested model became a dict) | the snapshot is parsed back and every field gets its own value and type; a field with `exclude=True` is left as it is | nothing |
| `Document.replace_many()` ran `ValidateOnSave`, `Replace` before-hooks, write, and `Replace` after-hooks one document at a time | validates all documents first (`ValidateOnSave`), runs all `Replace` before-hooks, sends one bulk write, then runs all `Replace` after-hooks; if any document fails validation, no hook runs and nothing is written | do not rely on per-document interleaving of hooks and writes |
| `array_filters` passed as a `tuple` failed at the driver with `TypeError` | any non-`list` `array_filters` (including `tuple`) raises `UpdateError` upfront with a hint | pass a `list` of filter dicts |
| `beanie.actions.OnConflict` | removed (along with `on_conflict=` on `update()`/`set()`/`inc()`) | use plain `update()`/`set()`/`inc()` or `save()` |

### The bulk writer

| Was | Now | What to do |
|---|---|---|
| a writer was bound to ONE collection; `operations` was a plain list | a writer takes operations of several collections; `operations` is read only (`len` and `clear()` work, `append` and assignment do not); `add_operation` is now private (`_add_operation`) | use document and query write methods with `bulk_writer=writer` |
| on MongoDB 8.0 a failed `commit()` of one collection raised the driver's `BulkWriteError` | the client bulk write is used and the error is a Beanie error with the client bulk write error in its cause | catch the Beanie error |
| a block closed by an exception left the queue unsent in the writer | the queue is dropped, nothing is sent | do not call `commit()` on such a writer later |
| `insert_one(..., bulk_writer=w)` did not validate | validates when it is queued (`validate_on_save=True`) | fix the data before queueing |
| `save(bulk_writer=w)`: `bulk_writer` slipped into the extra arguments of the update | `bulk_writer` is a parameter of `save`; the whole cascade is queued; a `session` next to a writer is refused (`NotSupportedError`): give it to `BulkWriter(session=s)` | nothing |
| `BulkWriter` remembered its database from the first queued operation at commit time | it remembers its database when it is created; an operation of a class of another database raises a Beanie error | create the writer inside the right `Database` block |

### Renamed methods and removed helpers

| Was | Now | What to do |
|---|---|---|
| `Auth.get_user(user_id)` | `Auth.find_user_by_id(user_id)` (a find gives one thing or `None`, a get raises) | rename |
| `Document.set_collection`, `set_database`, `set_collection_name` | `_set_collection`, `_set_database`, `_set_collection_name` (`AttributeError` for the old names) | stop calling the setters |
| `IndexModelField.find_index_with_the_same_fields`, `Link.repack_links`, `IndexModelField.list_difference`, `MigrationSettings.get_env_value` | removed, no alias (`same_fields`, `Link.fetch_one`, `from_pymongo_index_information` stay) | remove the call |
| `beanie_references_only` pydantic context | no option: a fetched link is written whole, a link that was not fetched in the database shape (`DBRef`, `{"$ref", "$id"}` in JSON), a cycle is cut to that shape; read the document without `fetch_links` for a light dump | see section 6 |
| new: `a.is_same_database(b)` on documents and queries | `==` compares data only | use it where you relied on `==` to tell the database |
| `Model.get_model_type()` | still works and warns (DeprecationWarning): it is `Model.beanie_model.model_type` | use `Model.beanie_model.model_type` |

### Deprecated members

Every deprecated method, property, and enum member in `beanie._deprecation.MEMBERS` still works in 3.0 and emits a `DeprecationWarning` naming its replacement:

| Deprecated member | Replacement |
|---|---|
| `Model.get_settings()` | `Model.beanie_model.settings` |
| `Model.get_collection_name()` | `Model.beanie_model.collection_name` |
| `Model.get_bson_encoders()` | `Model.beanie_model.bson_encoders` |
| `Model.get_model_type()` | `Model.beanie_model.model_type` |
| `Model.get_link_fields()` | `Model.beanie_links.fields` |
| `Model.use_state_management()` | `Model.beanie_model.use_state_management` |
| `Model.inspect_collection()` | `Model.beanie_model.inspect_collection()` |
| `Document.is_changed` | `Document.beanie_state.is_changed` |
| `Document.has_changed` | `Document.beanie_state.has_changed` |
| `Document.get_changes()` | `Document.beanie_state.changes()` |
| `Document.get_previous_changes()` | `Document.beanie_state.previous_changes()` |
| `Document.rollback()` | `Document.beanie_state.rollback()` |
| `Document.sync()` | `Document.refresh()` |
| `Document.get_saved_state()` | `Document.beanie_state.saved_state` |
| `Document.get_previous_saved_state()` | `Document.beanie_state.previous_saved_state` |
| `pymongo_db` | `Model.beanie_model.pymongo_database()` |
| `pymongo_collection` | `Model.beanie_model.pymongo_collection()` |
| `MergeStrategy.local` | `MergeStrategy.LOCAL` |
| `MergeStrategy.remote` | `MergeStrategy.REMOTE` |
| `Granularity.seconds` | `Granularity.SECONDS` |
| `Granularity.minutes` | `Granularity.MINUTES` |
| `Granularity.hours` | `Granularity.HOURS` |
| `GeoWithinTypes.Polygon` | `GeoWithinTypes.POLYGON` |
| `GeoWithinTypes.MultiPolygon` | `GeoWithinTypes.MULTI_POLYGON` |

See the entries: [Document.sync()](#documentsync), [update(), set() and inc() of a document are plain commands](#update-set-and-inc-of-a-document-are-plain-commands), [Settings of Document.save go by name only](#settings-of-documentsave-go-by-name-only), [replace, save_changes and delete take settings by name only](#replace-save_changes-and-delete-take-settings-by-name-only), [register_action and hook decorators take enums only](#register_action-and-hook-decorators-take-enums-only), [insert_many and insert_one with a writer run the Insert hooks](#insert_many-and-insert_one-with-a-writer-run-the-insert-hooks), [Write with find options that make no sense, and limit before update](#write-with-find-options-that-make-no-sense-and-limit-before-update), [A dict that lost a key, and the state after sync()](#a-dict-that-lost-a-key-and-the-state-after-sync), [Second commit and empty commit of a BulkWriter, writer.operations](#second-commit-and-empty-commit-of-a-bulkwriter-writeroperations), [Writes with a BulkWriter happen at commit()](#writes-with-a-bulkwriter-happen-at-commit), [A write on a bulk writer finishes at the commit](#a-write-on-a-bulk-writer-finishes-at-the-commit), [A stale replace in a BulkWriter raises RevisionConflictError at commit](#a-stale-replace-in-a-bulkwriter-raises-revisionconflicterror-at-commit), [Flat names of Document: is_changed, get_changes(), get_settings(), get_link_fields()](#flat-names-of-document-is_changed-get_changes-get_settings-get_link_fields).

## 5. Initialization and classes

`init_beanie` checks more, and says what to fix. The checks fire at start, so a deployment finds them before the first request.

| Was | Now | What to do |
|---|---|---|
| `Settings.class_id`, `Settings.class_id_value` | `Settings.class_key`, `Settings.class_value` (next to `revision_key`, `deleted_key`); the old names are accepted with a `DeprecationWarning` once per class, in the setup, in the settings check and in introspection (one alias table) | rename; the removal date is not set |
| the class id of a child with `class Settings(Parent.Settings)` took the value of the parent | it is taken from the `Settings` of the class itself: the child gets the normal id built on the parent (`dog.P2`, not `dog`) | **silent for stored data:** documents stored under the old id are read as the parent class; check stored `_class_id` values if you used this form |
| two classes of one family with the same class id were accepted, the last one won | `init_beanie` raises `NotSupportedError` naming both classes and the id | give each class its own `class_value` or none |
| a row whose class value has no class was read as the base class without a word (a `UnionDoc` raised `DocWasNotRegisteredInUnionClass`) | `UnknownClassValueError` (a `StateError`) naming the class value, the model and the collection; a row without any class value still reads as the root; normal family queries are narrowed to known classes | restore the class or migrate the rows |
| `init_beanie` again with a parent emptied its child list | the children stay registered, a child of the same name is replaced | nothing |
| `Document` with bare `id: Any` (including `Any \| None` and `Annotated[Any, ...]`) passed `init_beanie()` | refused at `init_beanie()` with `ModelError` and a hint to declare one concrete type | declare a concrete `id` type (`PydanticObjectId`, `UUID`, `str`, `int`, `dict[str, Any]`) () |
| `Link` or `BackLink` declared inside a nested `BaseModel` passed `init_beanie()` silently | refused at `init_beanie()` with `ModelError` naming the dotted field path | move `Link` / `BackLink` fields to the `Document` root () |
| a `Link` or `BackLink` in a shape outside the supported eight (`dict[str, Link[X]]`, `Link[X] \| Link[Y]`, `tuple[Link[X], ...]`, `list[list[Link[X]]]`, `set[Link[X]]` and so on) was taken as a plain field, links never resolved | `ModelError` naming the class and the field and listing the shapes | use a supported shape |
| `Annotated[T, Indexed(T, ...)]` passed `init_beanie()` silently and created no index | refused at `init_beanie()` with `ModelError` (`Write Annotated[T, Indexed(...)].`) | remove the repeated type argument inside `Indexed(...)` () |
| `Document.Settings.single_root_inheritance` | removed; raises `ModelError` at `init_beanie()` | use `Settings.is_root = True` () |
| inner `class Collection:` (legacy Beanie 1.x settings class) | removed; raises `ModelError` at `init_beanie()` | rename to `class Settings:` |
| `init_beanie(..., document_models=[])` (empty model list) | raises `InitError` | pass at least one `Document` or `View` class |
| `save()` on a time-series `Document` sent an upserting `replace_one` that failed on the server | raises `NotSupportedError` upfront with hint `Use insert().` | call `insert()` on time-series documents () |
| `Settings.projection` on a class of a family was accepted and gave wrong reads | `NotSupportedError` at `init_beanie` naming the class; plain classes and views keep it; a child that only inherits the parent's projection is not counted | remove it |
| `Settings.timeseries`: an existing collection of that name was used as it was | `InitError` naming the class, the collection and the difference (not a time series collection, or the option with both values); two classes of one collection create it once, different options on them are an error | align the options or the collection |
| indexes of a class family were decided class by class: each class dropped the indexes of the others (with `allow_index_dropping=True`) | decided together: an index is dropped only when no class of the family declares it, dropping runs once per collection; the same key with different options is `InitError` naming the collection, both classes and the key | declare all family indexes on the root model |
| two indexes on the same fields with different options were merged silently | a warning on the logger `beanie._odm.fields.indexed`; index descriptions are equal only when the keys match fully (names, directions, order), so all declared indexes are created; a subclass index replaces a base index when the keys are exactly the same or the explicit name is the same | **silent:** a project that relied on the old override by field names gets two indexes; the old one is dropped only if index dropping is on |
| `Optional[Indexed(str, unique=True)]` and `Indexed(str, unique=True) \| None` created no index | `Optional[Indexed(str, unique=True)]`, `Indexed(str, unique=True) \| None`, and the optional `Annotated` forms (`Annotated[str \| None, Indexed(unique=True)]`, `Optional[Annotated[str, Indexed(unique=True)]]`, `Annotated[str, Indexed(unique=True)] \| None`) all create the unique index at the next `init_beanie` | **before the update check your data:** a unique index fails to build when the data holds repeated values or more than one null or missing value (the start of the application then fails with the database error). See [Optional indexed fields upgrade](../odm/indexed-optional-upgrade.md) () |
| compound indexes that contain `_id` (`{a: 1, _id: 1}`) were invisible to the index setup | only an index with exactly one key `_id` ascending is skipped; such a compound index that a model declares is no longer created again at every start; one that no model declares is dropped when `allow_index_dropping=True` | declare it in the model, or keep `allow_index_dropping` off |
| views: an old view with a changed source or pipeline stayed silently; `recreate_views=True` rebuilt every view at every start | `init_beanie` raises `ViewChangedError` and says what differs; `on_view_change` is the one switch, the enum `ViewChange` (`RAISE`, `RECREATE`, `WARN`, text spellings work, an unknown value is `InitError`); `recreate_views=True` is an alias of `RECREATE` with a `DeprecationWarning` and rebuilds a view only when it differs; a plain collection with the name of a view raises `ViewChangedError` in every mode and is never dropped (before, `recreate_views=True` dropped it with its data) | choose `on_view_change`; rename a view or a collection that clash |
| a repeated `init_beanie` with `use_cache=False` left the old cache object and its registration | the cache is reset first: the class has no cache backend and nothing is registered; with `use_cache=True` a new empty cache | nothing |
| `init_beanie` with something in `document_models` that is not a model: `AttributeError`; the client Beanie had made stayed open | `InitError` naming the item, before any client is made; any other failure while the models are prepared closes the client Beanie made; a client you gave with `database=` is never closed | nothing |
| `get_settings().pymongo_collection` followed one database | `get_pymongo_collection()` (also with `database=`) follows `async with Database(db)`; `get_settings().pymongo_collection` stays the collection of the init database and, like `get_settings().pymongo_db`, gives a `DeprecationWarning`; `Model.get_pymongo_database()` follows a block too; the cache scope is `"<database>.<collection>"`; new: `Database`, `add_database`, `init_beanie(databases=)`, `Model.beanie_model.database("name")`, `Model.beanie_model.databases`, `DatabaseMismatchError` | use `Model.beanie_model.database("name")` to switch named databases and `get_pymongo_collection()` to follow a block |
| a query took the database of the class when it was awaited | a query remembers its database when it is made (also with one database); the update and the delete made from a find run in the database of the find; documents compare equal by data whatever their database (`a.is_same_database(b)` tells the database) | **silent, rare:** `q = Product.find()`, then `init_beanie(database=other)`, then `await q.to_list()` now reads the old database |
| state management compared values by Python `!=`; a snapshot was a live dict | strict by type (int `1` to float `1.0` is a change; `NaN` equals `NaN`); `beanie_state.saved_state` and `previous_saved_state` are read-only copies (changing one, or a dict or list in it, raises `SnapshotChangeError`; assigning them raises `SnapshotAssignmentError`, also an `AttributeError`: use `snapshot()` or `rollback()`; `dict(...)` or `copy.deepcopy(...)` gives a changeable plain copy); `saved_state["_id"]` is a plain `bson.ObjectId`, `Int64` is preserved as `Int64`; the snapshot of `update()` is taken before its after-hooks; a before-update hook is compared strictly | **silent:** code that reads or changes the snapshot |
| `get_changes()` and `get_previous_changes()` did not name a field that became `None` with `keep_nulls` off | name it as `field: None` (nested `inner.x`, a key removed from a dict is `data.key: None`); a null that became missing is named `{"d.k": None}`; `beanie_state.changes()` is empty exactly when `beanie_state.is_changed` is False; new property `beanie_state.has_pending_write` (True exactly when `save_changes()` would change the stored record) | with `keep_nulls` off a field left out of the row comes back as its default, so give a field that is set to `None` the default `None` |
| `get_changes()` / `beanie_state.changes()` and `previous_changes()` gave the stored forms (`Decimal128`, `Binary`, a list for a set) | they give the values of the fields (`Decimal("2")`, the enum member, the `UUID`, a `set`); a nested model inside a dict or list and a dict key that is not text stay in the stored form | **silent:** code that compared a change with a stored form (`Decimal128("2")`) |
| `save_changes()` with nothing changed ran the `ValidateOnSave` and `SaveChanges` hooks and the `validate_on_save` check, and sent nothing | it runs no hook and no validation and sends nothing (it returns `None`); a document with an edit runs them once | **silent:** code that counted on a `SaveChanges` hook for every call, such as an audit line |
| 2.2.0 lost a `Field(exclude=True)` field (also inside a nested model) after `save()` (new and stored document), `update()`, `set()`, `save_changes()`, and after `insert()` and `replace()` of a class with `validate_on_save` (which re-parsed the dump of the object, a dump without the excluded field): the object held the default (`token="mine"` became `"t"`); `insert()`, `replace()` and `insert_many()` without `validate_on_save`, and `insert_many()` with it, kept the value | every write keeps the value of the object, also inside a list or tuple item, a dict value, a set member and a frozen nested model: `insert()`, `insert_many()`, `save()`, `save_changes()`, `update()`, `set()`, `replace()`, `replace_many()`; a reload still gives the default because the field is never stored | **silent:** code that read the default after a write |

See the entries: [Unknown Settings attribute is refused at init](#unknown-settings-attribute-is-refused-at-init-also-fastapi-users-db-beanie), [Init](#init), [id annotated int | str](#id-annotated-int-str), [A link to a class not given to init_beanie](#a-link-to-a-class-not-given-to-init_beanie), [Indexed(type, ...)](#indexedtype), [hidden marker in json_schema_extra](#hidden-marker-in-json_schema_extra), [Removed Settings keys](#removed-settings-keys-union_doc_alias-lazy_parsing-and-action_conflict_resolution-lazy_parse), [UnionDoc and Settings.union_doc](#uniondoc-and-settingsunion_doc), [A nested dict that lost a key is written whole](#a-nested-dict-that-lost-a-key-is-written-whole), [A dict that lost a key, and the state after sync()](#a-dict-that-lost-a-key-and-the-state-after-sync), [A failed init_beanie() leaves no half-configured class](#a-failed-init_beanie-leaves-no-half-configured-class).

## 6. Links and queries

### A query is immutable

In 2.x a step of a query (`limit`, `sort`, `skip`, `find`, `set_session` and the others) changed the query and returned the same object. In 3.0 every step returns a NEW query and the query it was called on stays as it was. This holds for `find()`, `find_one()`, the update, delete and aggregation queries, and for `Frame`.

Was (2.x), now (3.0):

```python
query = Product.find()
query.limit(5)                      # 2.x: the query is limited to 5
rows = await query.to_list()        # 2.x: at most 5 rows; 3.0: ALL rows

query = query.limit(5)              # 3.0: keep the result of the step
rows = await query.to_list()        # at most 5 rows
```

**Silent:** Python cannot see that the result of a step was dropped, so there is no error with a hint. A line such as `query.limit(5)` is valid and does nothing. Code that assigns or chains the result (`query = query.limit(5)`, `await Product.find().limit(5).to_list()`) works as before. To find the lines to fix, search your code for lines that start with a query name and a step: `query.sort(`, `query.limit(`, `query.skip(`, `query.find(`, `query.set_session(`.

Also:

- `find(...).update(..., session=s)`, `.delete(session=s)` and `.upsert(..., session=s)` no longer set the session of the `find` query. The session goes to the write only; the `find` keeps the session it had.
- A query can be kept in a module constant and shared between tasks and threads.

See [A step returns a new query](../odm/find.md#a-step-returns-a-new-query) in the query documentation.

See the entries: [A query is immutable, a step returns a new query](#a-query-is-immutable-a-step-returns-a-new-query).

### Sort, skip, limit, aggregate, distinct

| Was | Now | What to do |
|---|---|---|
| `find(...).sort("-price").limit(3).frame()` dropped the sort, skip, limit and `fetch_links` of the find query | they are carried into the Frame pipeline; the steps after `frame()` run on those rows | **silent:** code that put sort or limit before `frame()` and relied on them being ignored gets fewer or reordered rows |
| `Frame.sort("a").sort("b")` sorted twice (order by `b` only); a repeated field kept the last direction; `frame.sort("id")` and the Python name of an aliased field went to the database as written | calls that follow each other are one sort in the order of the keys (`a` then `b`); the sort of the query the Frame came from counts as the first call; a repeated field is a query error naming the field and both directions; `clear_sort()` resets the last run; `sort(..., merge=True)` appends and drops the earlier mention; a step between two calls (filter, limit, `group_by`) separates them; a text key that is not a column is an error at once (`"id"` says the id is stored as `_id`) | put a step between the two calls, or use `clear_sort()`, to keep the old meaning |
| a sort key given twice: with `fetch_links`, a search stage or `aggregate()` the last direction won; a plain query sent both keys | both modes raise a Beanie error that names the field and both directions (`sort("+price", "-price")`, `sort("price").sort("-price")`); a second `sort()` call adds keys, it does not replace | remove the repeated key |
| `find().limit(3).aggregate([group_stage])`: the limit of the find did not cut the documents that go into your stages | calls made before `.aggregate()` apply before your stages and cut the documents that go into them; the query returned by `.aggregate()` has its own `sort`, `skip`, `limit` that apply after your stages; the order is always sort, skip, limit | **silent:** to keep the old result move the call behind `.aggregate()`: `Product.find().aggregate([group_stage]).limit(3)` |
| `sum('price')`, `avg`, `max`, `min` with a field name summed the path `$price` even when the field has `Field(alias='p')` | the name is turned into the stored name, like in `find` and `sort` | nothing (a field given as `Model.price` was already right) |
| `distinct()` with `fetch_links`: a path through a list of embedded documents gave one list per document | both modes give what the server's `distinct` returns (flat list), also for a path through two lists, a position (`tags.0`) and a list of links | a result over 16 MB still stops the plain mode (limit of the command) |
| a `$text` inside `$or` or a nested `$and` in pipeline mode failed at the server | `QueryError` when the pipeline is built, with the rewrite (put `$text` at the top level or in one branch of the top-level `$and`); a `$text` together with a search stage is refused the same way | rewrite the filter |
| a class id key inside `$and`, `$or`, `$nor` of a find on a family or union class: Beanie only looked at the top level | `QueryError` naming the class id field; a class id key at the top level works as before | give it at the top level |
| `find({'door._id': x})` on a model with a `Link` field `door` (no `fetch_links`) matched nothing; for expressions every `._id` substring was replaced (`door._identity` became `door.$identity`) | only a whole segment `_id` is rewritten to `$id`, for expressions and for string keys whose first part is a link field | nothing |

See the entries: [sort() with a wrong key](#sort-with-a-wrong-key), [skip(-5) and limit(-5)](#skip-5-and-limit-5), [Wrong arguments to aggregates, skip, limit, find_all and the many methods](#wrong-arguments-to-aggregates-skip-limit-find_all-and-the-many-methods), [Chained comparison, fields of two models, sum/avg/max/min of a non-field](#chained-comparison-fields-of-two-models-sumavgmaxmin-of-a-non-field), [distinct takes session by name and checks the key](#distinct-takes-session-by-name-and-checks-the-key), [aggregate() of a find with a limit](#aggregate-of-a-find-with-a-limit).

### Links and back links

| Was | Now | What to do |
|---|---|---|
| `model_validate_json` kept a plain dict for a `Link` (and for a `BackLink`) | the same objects as in Python mode: `{id, collection}` gives an unfetched `Link`, a bare id text gives a `Link`; `{"collection": "car"}` gives an empty `BackLink`; a model with a required `BackLink` no longer fails | code that read `owner["id"]` must use the link |
| a fetched `BackLink` dumped as `{"collection": ...}`; cycles looped | the dump shows nested documents; a document already on the current path is written as the database shape (`DBRef` in python mode, `{"$ref", "$id"}` in JSON); the dumped root counts as on the path | a dump with nested documents can be large; a link that was not fetched was `{"id", "collection"}` in 2.x and is `{"$ref", "$id"}` (JSON) or a `DBRef` (python) now |
| a `BackLink` field accepted any value (became an empty `BackLink`); `BackLink[int]` failed only when a value was checked | pydantic validation error for a value that is not `None`, a `BackLink`, a dict or a model; `BackLink` without a type argument or with a non-document class raises `ModelError` at class declaration | fix the value or the type |
| `model_validate` of a class with a `BackLink` with `None`, a list: a bare `TypeError` | the usual pydantic `ValidationError`; `from_attributes=True` is accepted | |
| `Link` had no equality, hash by identity, a memory address in `repr` | equal when the `DBRef` and the target class are equal (hash from the same); `BackLink` equal by target class; text `Link(Car, DBRef('cars', ObjectId('...')))` and `BackLink(Car)`; a document with an unloaded `Link` equals its twin | |
| `Link["Name"]` with a name nobody registered: a bare `KeyError` | `ModelError` naming the class name (through a model field pydantic hands it out as `ValidationError`); the declaration still passes | change the `except` |
| a collection that is not text in `{id, collection}`: a raw `TypeError` | `ValidationError` located at the field | |
| a reference to another collection than the class of the `Link` was accepted and the collection was ignored at load | one rule: the collection of a reference must be the collection of the target class (a family: the family collection; a union member: the union collection), else `ValidationError` naming the model, the field, both collections and the id; this holds for the dict, the `DBRef`, a ready `Link` and for the read from the database | **silent, data:** a stored `DBRef` with another collection (after a renamed collection or a changed class) makes `find_one` fail. Fix the references; the docs give a recipe (an update with an aggregation pipeline that sets the collection of the `DBRef`). To audit or migrate corrupt legacy rows without aborting on the first failure, use `FindMany.raw()` / `FindOne.raw()` or `find(..., on_error=OnError.COLLECT)` (see [Finding](../odm/find.md)). |
| a bad id for a `Link` whose class is not initialized: the error of an uninitialized class | `ValidationError`; a good id for such a class is accepted and the link holds the id and the class; reading `ref`, `to_ref()`, comparing, hashing, dumping and fetching give `CollectionNotInitializedError` until `init_beanie` | |
| `Link.fetch_list` merged repeated links (the list got shorter and the next `save()` wrote the shorter list); links of different classes raised `QueryError`; a model of another class in a `Link[Order]` field was parsed as an order | one result per input element in the input order (`[anna, anna, bob]` gives `[Anna, Anna, Bob]`; a repeated link is two equal documents, not one object); links to different classes are loaded (one query per class); a target that is gone stays a `Link` in its place; a model of another class raises `ModelError` | **silent:** code that relied on the merged list |
| `find(..., fetch_links=True)` and `get(..., fetch_links=True)` on a list of links dropped a target that was gone (and the next `save()` wrote the shorter list) | keeps an unfetched `Link` in place of the gone target in the list, matching `fetch_all_links()` and `Link.fetch_list` | **silent:** filter unresolved items with `[w for w in doc.items if not isinstance(w, Link)]` before reading target fields () |
| `insert(WRITE)` followed only forward links; `replace(WRITE)` raised `MissingIdError` for a new linked document | every cascade follows the forward links and the back links of the object in memory; `insert(WRITE)` writes the back-linked documents after the owner; `replace(WRITE)` inserts a new linked document as `save` does; a document already on the path (a cycle) is handled once | code that called `insert(WRITE)` on an object holding back-linked documents in memory, or that caught `MissingIdError` |
| `delete(link_rule=DELETE_LINKS, session=s)` deleted the linked documents outside the session | the whole cascade runs in the session | |
| the JSON schema name of `PydanticObjectId` was `PydanticObjectId`; the pattern was lower case hex only | `$defs` has `BeanieObjectId` (the old name stays an alias in Python) and the pattern accepts upper case hex | regenerate the OpenAPI client |
| `Order.find(Order.customer.city == "Oslo").update(...)` and `.delete()` (a criterion on a field of a linked document) matched nothing and gave no error | two steps: the ids are read through the links, then the update or the delete runs on those ids; the two steps are **not atomic**, a row that changes between them may be missed or changed by mistake. A `bulk_writer` refuses such a write with a `QueryError` and a hint | read the result, or run the call in a transaction when the rows must match at the moment of the write. See [Update and delete through a link](../odm/multi-doc-atomicity.md#update-and-delete-through-a-link) |

See the entries: [Absent back links are None or []](#absent-back-links-are-none-or), [Links](#links), [None for a required PydanticObjectId or Link field](#none-for-a-required-pydanticobjectid-or-link-field), [Settings of Link.fetch and the FindOne and FindMany verbs go by name only](#settings-of-linkfetch-and-the-findone-and-findmany-verbs-go-by-name-only).

### Reads, cache, state of a query

| Was | Now | What to do |
|---|---|---|
| a write through Beanie left cached results until they expired | new `Model.clear_cache()` makes all cached results of the model stale | call it after a transaction, a migration or a change by another program |
| reads with a session could take a result from the cache | a read with a session always goes to the database and stores nothing; `ignore_cache` works with `fetch_links` | |
| a cached result was shared; a network cache gave naive datetimes; a hit on `aggregate` still sent the pipeline | a cache hit returns a copy and decodes with the BSON options of the collection; a hit does not touch the server | |
| a cache backend error made `find()` raise | `get` counts as a miss, `set` as not cached; the first error is a warning on the logger `beanie.cache` | |
| `find(x)` and `find(x, fetch_links=True)` (or two queries that differ in `nesting_depth`, `collation`, `hint`) shared one cache key; an aggregation's key ignored its pymongo arguments; `to_list(5)` cached 5 rows under the key of the full query; `find_one(fetch_links=True, ignore_cache=True)` dropped `ignore_cache`; `cache_capacity=0` raised `KeyError` | the links, the nesting depth and the pymongo arguments are part of the key (also for `aggregate`); a call with a length neither reads nor writes the cache; `ignore_cache` is passed on; `cache_capacity=0` caches nothing | **silent:** results of cached queries could be wrong before |
| a custom cache backend had no contract | a subclass of `CacheBackend` with three methods: `get(scope, key)` returning `CacheRead(value, version)`, `set(scope, key, value, version)`, `invalidate(scope)`; `bind_codec_options(scope, options)` and `close()` have a default that does nothing; an object that lacks any of the five members is refused at `init_beanie` with a `CacheError`; `LRUCache` is in `beanie.cache` | |

## 7. Expressions

`Model.field` is a `FieldRef` now, not a `str` subclass. The names are checked when you write them, see the find page of the ODM guide. The rows below are the changes you can notice.

| Was | Now | What to do |
|---|---|---|
| `Model.a == Model.b` is a plain `bool` (`str.__eq__`); `!=` an always true object | an `Eq` operator whose truth value is "the same field" (`!=`: "different fields") | build the filter with `find(Model.a == Model.b)`, do not test it with `if` |
| `Model.field` is an `ExpressionField`, a `str` subclass: `isinstance(Model.field, str)` is true and it can go to pymongo as it is | `FieldRef`, not a `str` | use `str(Model.field)` where a text is needed, also for raw pymongo calls |
| `"$" + Model.field`, `Model.sub + ".x"`, and `"sub." + Model.field` returned a plain `str` | builds a `beanie.agg.AggExpr` expression object; passing an `AggExpr` to a raw `aggregate()` pipeline, update pipeline, or `Expr()` raises `QueryError` with a hint | write `f"${Model.field}"` or `"$" + str(Model.field)` when a string path is needed () |
| a typo such as `Model.category.nam` is an attribute on a `str`-like object and fails later, or gives a wrong query | `UnknownFieldError` at the attribute, with a hint (a `QueryError` and an `AttributeError`); a typo in the first name (`Model.pricee`) is a plain `AttributeError` | fix the name |
| `Model.field["key"]` on a field that is not a dict is accepted | an error at the subscript; a text key is for a dict field, an integer is a position in a list (`Order.cards[0].number` is `cards.0.number`) | |
| names of `str` methods (`Model.title`, `Model.count`, `Model.index`) hit the method of `str` | they are fields | |
| a path written as text below a model (a `Frame` column) was checked | a text path is not checked, only references are | write the reference to get the check |

See the entries: [Private attributes _class_id, _children, ...](#private-attributes-_class_id-_children-_cache-_link_fields-and-_has_soft_delete), [Error text for a name that starts with an underscore](#error-text-for-a-name-that-starts-with-an-underscore), [ExpressionField is FieldRef](#expressionfield-is-fieldref).

## 8. Operators

| Was | Now | What to do |
|---|---|---|
| `Near(...)` and `NearSphere(...)` dropped `max_distance=0` and `min_distance=0` (zero was treated as not set, so `max_distance=0` meant no limit) | a distance that is not `None` is sent: `$maxDistance: 0` matches only the point itself | **silent:** check geo queries that passed 0 |
| `ElemMatch(field, {...}, price=5)` (a dict and keyword conditions together): the keywords were dropped without a word, so the filter was wider than written (also in `update_many` and `delete`) | `QueryError`, raised when the operator is built, that shows the merged call | **silent in 2.x:** put every condition in the dict, `ElemMatch(field, {..., 'price': 5})` |
| `find(True)`, `find_many(False)`, `find_one(True)` (bare `bool` criteria) | refused at call time with `QueryError` | pass a filter mapping or Beanie comparison expression |
| `Where("this.price > 10")` | removed; use a normal comparison, `Expr(...)` or a raw filter dict (`{"$where": "..."}` is still accepted by MongoDB where the server allows it) | rewrite |
| `And()`, `Or()`, `Nor()` without operands, a `Not` with a `$` key or with more than one key, a bool operand: `AttributeError` or accepted; `Nor()` sent an empty `$nor` | `QueryError`, raised when the operator is built (also for a bool at any position); `And(x)` and `Or(x)` with one operand keep returning the operand | change `except AttributeError` |
| `Not(Or(a, b))`, `Not(And(a, b))`, `Not(Expr(e))`: `AttributeError` | `Not(Or(a, b))` builds `{$nor: [a, b]}`, `Not(And(a, b))` builds `{$nor: [{$and: [a, b]}]}`, `Not(Expr(e))` builds `{$expr: {$not: e}}`; unsupported forms (`Not(Nor(...))`, other `$` operators, several keys, an empty body) raise `QueryError` with a hint; `Not({})` no longer raises `IndexError` | nothing |
| `NotIn(Model.a, Model.b)` with a column built `$expr` with `$nin`, which the server rejects | `{$expr: {$not: [{$in: [...]}]}}`; as with `In`, the column must be an array | |
| `Box(...)` had `lower_left` and `upper_right` only | the read-only property `Box.coordinates` is added; the old names stay | nothing (an addition) |

## 9. Migrations

| Was | Now | What to do |
|---|---|---|
| `BEANIE_ALLOW_INDEX_DROPPING=false` turned dropping ON (any text was true); a missing connection string became the text `"None"`; a missing path was a `TypeError`; an explicit 0 or false lost to the environment | `true/1/yes/on` and `false/0/no/off` are read in any case, other text is an error that names the setting; a missing `connection_string`, `database` or `out` stops with a message that says where to set it (`MigrationSettingsError` in Python); a given value wins over the environment; `distance` must be a whole number | check the variables of your deployment |
| `beanie migrate`, `beanie new-migration` | `beanie migrations run`, `beanie migrations new` (old names are hidden aliases with a warning) | see section 1 |
| `-p`, `--path` options of `beanie migrate` / `beanie new-migration` | `--out` on `beanie migrations run` and `beanie migrations new` (`-p` and `--path` stay as hidden deprecated aliases that emit a `DeprecationWarning`) | replace `-p` / `--path` with `--out` in scripts and CI |
| functions of a `Forward` or `Backward` class ran sorted by name; string annotations (`from __future__ import annotations`) failed | functions run in the written order; string annotations are resolved (an unresolvable one raises a `TypeError` that names the function) | reorder files that relied on the alphabetical order |
| the log was written after the commit; `iterative_migration` kept all converted documents and ran all writes together | data and log commit together with `use_transaction` (without a transaction they are still two commits); at most `batch_size` converted documents are in memory and one write runs at a time | |
| assigning a whole dict to a field of `output_document` merged by keys | the dict replaces the old value (`{}` clears it); `output_document.data.k = 1` still changes one key but is deprecated (a `DeprecationWarning` and a WARNING log record for every use, an error in a later release) | assign the whole nested value, `output_document.address = Address(...)`; to keep old keys copy them from `input_document` |
| a plain `def` under `@iterative_migration` failed at the first document; `batch_size=0` meant one batch | `MigrationDefinitionError` when the decorator is applied (the text asks for `async def`); `batch_size` must be an integer from 1 (0, negative or not an integer is an error): use a large number for one batch; the error text names `input_document` and `output_document` | |
| `iterative_migration` on a class with `use_revision` silently wrote nothing | writes the documents over the stored ones without the revision check, with a new `revision_id` | **risk:** a change made by a user while the migration runs is overwritten: run it with the application stopped |
| `iterative_migration` did not read soft deleted rows | marked rows get the new fields too and stay deleted | |
| the `Replace` and `ValidateOnSave` hooks of the output class ran for each document (measured on 2.2.0); Insert, Save, SaveChanges, Update and Delete hooks did not | the same: the ValidateOnSave hooks run first, then the Replace hooks (before the batch is written and after it); `iterative_migration(run_actions=False)` turns them off; Insert, Save, SaveChanges, Update and Delete hooks never run there. A first 3.0 build skipped the ValidateOnSave hooks: fixed | nothing |
| `use_transaction`: the command line default (True) always won; `MigrationSettings(...)` without it gave `False` | three sources: the option, `BEANIE_USE_TRANSACTION`, `use_transaction` in `[tool.beanie.migrations]`; then `True`; `MigrationSettings(...)` without it gives `True` | pass `use_transaction=False` on a single server |
| `beanie new-migration -p some/new/folder` (a folder that does not exist) ended with a Python traceback, `FileNotFoundError`, exit code 1, and made no folder or file (measured on 2.2.0) | error "The migration folder ... does not exist" (exit code 1, the code of 2.2.0); `--create` makes it and prints one line; a path that is a file is refused | add `--create` |
| a migration file was loaded as the module `20240101_init` (its classes had `__module__ == "20240101_init"`; for a file named `json.py` that is the name of the real module) | the module name is `_beanie_migration_<random>_<file name>` | code that read `__module__` of a `Forward` class must change |
| a missing migrations folder: no error, `MigrationNode.build` read an empty folder (no migrations) | `MigrationFolderNotFoundError` (a `NotFoundError`, not a `MigrationError`: one parent class) naming the path, with a hint; the command `beanie migrations run` prints the text and the hint and exits with 1 | catch `NotFoundError`; create the folder or fix `--out` |
| a file that cannot be loaded stopped every command with a bare `ImportError` | `MigrationError` naming the file and the reason; `--ignore-file NAME` (repeatable), setting `ignore_files`, variable `BEANIE_IGNORE_FILES` skip a file for one run: it is not loaded and not run, an applied file stays applied, every such run logs one WARNING with the names and the source; order of sources: command line, variable (comma separated), `pyproject.toml`; a file the run needs, or an unknown name, is a `MigrationError` | |
| `beanie migrations run --backward` through a file without `Backward`: the log moved silently | `MigrationError` naming the file, nothing runs; an empty `Backward` class (as in the template) still works; a file without `Forward` is an empty migration | add a `Backward` class |
| a full backward run left no current record in `migrations_log` | both full and `-d N` runs to the start leave `root` current; a backward run with nothing applied does nothing (exit code 0, an info message) | code that reads `migrations_log` |
| `run_migrate` with a wrong direction or a negative distance ended with exit code 0 and nothing run | `MigrationSettingsError` before the client is created (names `FORWARD` and `BACKWARD`; says 0 for all or a positive number) | fix the config |
| `MigrationSettings.get_env_value` | removed | |
| Python 3.10, the `tomli` backport | Python 3.11 and newer (3.14 and 3.15 supported); `tomli` is gone from the extras | |

See the entries: [The functions of a Forward class run in the order they are written](#the-functions-of-a-forward-class-run-in-the-order-they-are-written), [With a transaction the data of a migration and its log entry commit together](#with-a-transaction-the-data-of-a-migration-and-its-log-entry-commit-together), [Writing into a nested name of output_document](#writing-into-a-nested-name-of-output_document), [Text and iterative_migration settings go by name only](#text-and-iterative_migration-settings-go-by-name-only), [Environment variables and settings of the migration runner](#environment-variables-and-settings-of-the-migration-runner), [beanie migrate and beanie new-migration](#beanie-migrate-and-beanie-new-migration), [A missing migration folder stops the command](#a-missing-migration-folder-stops-the-command), [migrations new into a folder that does not exist](#migrations-new-into-a-folder-that-does-not-exist), [An iterative migration converts soft deleted rows too](#an-iterative-migration-converts-soft-deleted-rows-too).

## 10. Other

### Requirements and packaging

| Was | Now | What to do |
|---|---|---|
| `pip install beanie`, pure Python | needs the separate `beanie-core` wheel (one abi3 wheel per platform), no pure-Python fallback; `BEANIE_PURE_PYTHON` no longer exists; Beanie raises `ImportError` with the pip command when the wheel is missing or of the wrong release line | install what your Beanie release asks for (`pip install -U 'beanie-core>=X,<Y'`), or build from `./rust` (see [Native core](../odm/native-core.md)) |
| `motor` (`AsyncIOMotorClient`) | `motor` is removed; Beanie uses PyMongo's native async driver (`pymongo>=4.18.3,<5.0.0`, `from pymongo import AsyncMongoClient`) | replace `AsyncIOMotorClient` with `AsyncMongoClient` |
| `pydantic>=2.4,<3` | `pydantic>=2.7,<3`; below pydantic 2.10 two models with the same name in different modules can mix `Link['Name']` | upgrade |
| Python 3.10 | Python 3.11 and newer, 3.14 and 3.15 supported | |
| Apache License 2.0 (Beanie 2.x on `v2` branch) | Business Source License 1.1 (`BUSL-1.1`) for Beanie 3.0 (`main` branch); free for non-production and organizations under $10M annual revenue and fewer than 250 employees | review [Licensing](licensing.md) before upgrading production systems |

### Stored data

| Was | Now | What to do |
|---|---|---|
| a set or `frozenset` field was written in iteration order | written as a sorted list when its items can be compared; `is_changed` no longer reports a change for an equal set; after an update the arrays of set fields in the database are sorted | |
| `SecretBytes` was written as `bytes` and the snapshot saw a false change | one rule for all bytes (`Binary`, subtype 0, the same stored form) | |
| `bson.Timestamp`, `bson.DatetimeMS` were refused | pass the encoder as they are | |
| an Enum member with a `Decimal`, a date, a `UUID`, a path or a tuple as value failed at the driver; with a `Path` base the member was written as `"P.A"` | the value passes the type table again (`Decimal` to `Decimal128`, a date to a datetime at midnight, a `UUID` to `Binary`, a path or `Url` or IP to text, a tuple to a list); a member whose value is a `Path` is written as `"/a/b"` | only cases that failed or were wrong before change |
| an Enum key of a dict stayed an Enum object and failed at the write | stored as `str(member.value)`, read back into the Enum by pydantic | |
| two dict keys, two fields or an extra field that give the same stored key: the last value won silently | `ModelError` in every such case, in the write and in the state snapshot; the text does not show values | make the keys different |
| custom encoders: the first fitting entry in the order of the mapping won | the entry for the EXACT type of the value wins, then the first fitting entry in mapping order (as in 2.x) | `{object: f_any, int: f_int}` gives `f_int` for `5` and `f_any` for `5.0` |
| `Field(exclude_if=...)` was ignored | the class is refused at `init_beanie` with a Beanie error naming the field; `serializer`, `computed_field`, `serialization_alias` stay ignored (see [Pydantic features not supported](../odm/defining-a-document.md#pydantic-features-not-supported)) | |
| `json_schema_extra` of an excluded field left its name in `required` | removed from both; an empty `required` is removed | |
| `inspect_collection` raised `ValidationError` on the first bad row of a model with a UUID, str or int id | returns status `FAIL` with the bad row and its own `_id`; `InspectionError.document_id` is any id, not only `ObjectId`. For bulk auditing or migrating corrupt rows, `FindMany.raw()` / `FindOne.raw()` and `on_error=OnError.COLLECT` are also available (see [Finding](../odm/find.md)). | |
| `re.Pattern` with `re.ASCII` or a `bytes` pattern in a bare `re.Pattern` field | refused at write time with `ModelError` | drop `re.ASCII` (MongoDB regexes are Unicode) and annotate bytes patterns as `re.Pattern[bytes]` |

### Upgrading the stored keys: `beanie compat`

2.x stored the revision of a document under `revision_id` and the soft delete mark under `deleted_at`. 3.0 stores them under `_revision_id` and `_deleted_at` (or under the names of the settings `revision_key` and `deleted_key`, or under the 2.x names when `v2_compatibility=True`). `init_beanie` does not look at the data. Until the rows are moved, a 3.0 reader finds no mark on a soft deleted row and no revision on a row that has one. `beanie compat` finds and moves them.

```text
$ beanie compat check --connection-string-env MONGO_URI --database shop --models shop.models
collection notes (Note): 12 rows with deleted_at, 0 with _deleted_at   -> run upgrade or set the key of the class
collection orders (Order): 0 rows with revision_id, 4310 with _revision_id   ok
collection tags (Tag): 3 rows with deleted_at, 5 with _deleted_at   CONFLICT: 3 rows with both
compatible: false
```

- `beanie compat check` reads only. The exit code is 1 when a collection waits for the upgrade or has a conflict; `--format json` gives the same report for a script. `--models` is a module with your document classes (repeatable); they need not be set up. A class that keeps the 2.x name by its settings, or by `--v2-compatibility`, is reported as kept.
- `beanie compat upgrade --models shop.models --out migrations` does not change data. It writes a migration file `<timestamp>_compat_upgrade.py` into the folder `--out` (`--create` makes the folder) and prints how many rows would move. Open the file and read it: it has a `Forward` and a `Backward` that call `beanie.compat.rename` for the classes that use a moved key. The command never runs the file: running is always the separate step `beanie migrations run --out migrations` (`--backward` moves the keys back). `--dry-run` writes nothing and shows the rows and the file text. `--reverse` makes a file that moves the keys back to the 2.x names. When there is nothing to rename the command says so and writes no file.
- A row that has both names of a key is a conflict. The command stops and writes nothing until you say which value stays: `--on-conflict keep-new` keeps the value under the 3.0 name, `--on-conflict keep-old` the value under the 2.x name.
- The command can be run again: it takes only the rows that still have the old key, so a run that was stopped is finished by the next one. Indexes on the old key name are not moved; `init_beanie(allow_index_dropping=True)` creates the new ones.
- The same from Python: `await beanie.compat.scan(database, models)` gives a `CompatReport` (a `CollectionReport` per collection, a `KeyReport` per key: `old_rows`, `new_rows`, `both_rows`, `mode`) and `await beanie.compat.rename(database, models, dry_run=False)` gives a `RenameResult` (`renamed`, `removed`).

Order for a live system: stop every 2.x writer (a 2.x application writes the old keys again), run `beanie compat check`, run `beanie compat upgrade --models shop.models --out migrations`, read the file, run `beanie migrations run --out migrations`, and only then start 3.0 without `v2_compatibility`. Run the upgrade (or keep `v2_compatibility=True`) before the first 3.0 writer starts: a 3.0 `save()` or `replace()` on a 2.x soft-deleted row permanently erases `deleted_at`, and a 3.0 soft delete creates a conflict row with both keys. If a 2.x writer ran after the upgrade, run the upgrade again (it writes a new file).

### The task queue and other modules

| Was | Now | What to do |
|---|---|---|
| `from beanie_batteries_queue import Task, Runner`, `Field(dependency_type=...)`, a `Runner` with no database connection, swallowed errors, naive `utcnow()` times | `from beanie.queue import Task, ScheduledTask, Queue, Worker, Runner, State, Priority, DependencyType`; `Field(json_schema_extra={"dependency_type": ...})`; `Runner(..., init=async_function_that_calls_init_beanie)`; errors are logged and the task is `FAILED`; times have a UTC time zone; a repeating `ScheduledTask` gets a new `created_at`; the extra `queue` stays but has no packages | table in `batteries/queue.md` |
| a `Task` subclass with `Settings(Task.Settings)`: the TTL index was a compound key, no TTL | a real TTL index on `created_at`, 1 day, with a partial filter for finished and failed tasks only; created and running tasks are never removed | a subclass whose own `Settings` does not inherit `Task.Settings` would get none of these indexes, so `init_beanie` refuses it (hint "Settings of Plain must inherit Task.Settings.") |
| `Frame.describe()` had `median=True` and failed on MongoDB 6.0 | `describe(...)` gives count, null count, mean, std, min, max and works on 6.0; `median=True` adds the column (MongoDB 7.0); a query through `QueryRunner` (MCP) with `$median` or `$percentile` on a server below 7.0 is refused before the call | |
| `fastapi-users-db-beanie` documents | need `init_beanie(..., strict_settings=False)` (note and example in `auth/frameworks.md`, "Move users from another system") | |
| Frame charts (`beanie.charts`) | a new feature of 3.0, no change for a 2.x user | |
| New v3 CLI and shared config | `beanie generate models` / `beanie generate app` scaffold models or a runnable FastAPI + Admin + MCP app from a live database, and `beanie admin` / `beanie mcp` share one `beanie.toml` (`--config` / `BEANIE_CONFIG`) | see [inspect, generate and diff](../odm/inspect-generate-diff.md) and [The beanie command](commands.md) |

See the entries: [MongoDB 6.0 is the oldest supported server](#mongodb-60-is-the-oldest-supported-server), [Servers older than MongoDB 5, AWS and Azure DocumentDB](#servers-older-than-mongodb-5-aws-and-azure-documentdb), [init_beanie fails on a MongoDB server older than 6.0](#init_beanie-fails-on-a-mongodb-server-older-than-60), [Stored keys of the revision and the soft delete mark get an underscore](#stored-keys-of-the-revision-and-the-soft-delete-mark-get-an-underscore), [bytearray and datetime.time are stored](#bytearray-and-datetimetime-are-stored).
