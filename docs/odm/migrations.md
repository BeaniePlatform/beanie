# Migrations

When your models change, the data in the database must change too. A migration is a Python file that does this change. Beanie runs the files in order, remembers which ones ran, and can also run them backward.

## Create a migration

Make a folder for your migrations, then create a new file in it with the command `beanie migrations new`:

```shell
mkdir migrations
beanie migrations new -n rename_name --out migrations
```

If the folder does not exist, `beanie migrations new` refuses and says so, so a typo in the path does not make a new folder. Add `--create` to make the folder (and its parents). The command then prints one line, `Created the folder migrations`:

```shell
beanie migrations new -n rename_name --out db/migrations --create
```

Beanie adds a file with the current time in its name, such as `20261113231054_rename_name.py`. Files run in the order of their names. The new file has two empty classes: `Forward` and `Backward`. `Forward` changes the data. `Backward` undoes the change.

## Change every document: iterative migration

Use an iterative migration when you change each document by itself, for example rename a field. Describe the old and the new shape of the document as two classes that use the same collection. Beanie reads each document as the old class, calls your function, and writes it as the new class.

Here the field `name` becomes `title`:

```python
from beanie import Document, DocumentConfig
from beanie.migrations import iterative_migration


class OldNote(Document):
    name: str

    beanie_config = DocumentConfig(name="notes")


class Note(Document):
    title: str

    beanie_config = DocumentConfig(name="notes")


class Forward:
    @iterative_migration()
    async def name_to_title(
        self, input_document: OldNote, output_document: Note
    ):
        output_document.title = input_document.name


class Backward:
    @iterative_migration()
    async def title_to_name(
        self, input_document: Note, output_document: OldNote
    ):
        output_document.name = input_document.title
```

- `iterative_migration()` gives an `IterativeMigration` (`beanie.migrations.IterativeMigration`) and the `direction` of a run is a `RunningDirections` member (`beanie.migrations.RunningDirections`: `FORWARD` or `BACKWARD`).
- Several migration functions in one `Forward` or `Backward` class run in the order they are written in the class, not sorted by name.
- The function must be an `async def` with the parameters `input_document` and `output_document`, and both must be annotated with document classes. Beanie checks this when the decorator is applied and raises `MigrationDefinitionError` if the function is not async, a parameter is missing, or an annotation is not a document class.
- Assign to `output_document` the fields that change. Other fields are copied from the input document. Reading a field of `output_document` changes nothing.
- A whole value you assign replaces the old one: `output_document.data = {"new": 1}` leaves `{"new": 1}` and `output_document.data = {}` empties the field. To change a nested value, assign the whole value: `output_document.address = Address(city="Oslo", zip=input_document.address.zip)` (the keys you leave out are the defaults of the model). Writing into a nested name, `output_document.address.city = "Oslo"`, still changes only `city` and keeps the other keys of `address`, but it is deprecated: every use gives a `DeprecationWarning` and a WARNING record in the log (logger `beanie.migrations`) with the written path and this hint, and a later release makes it an error. A misspelled name, `output_document.adress.city`, is refused with `MigrationDefinitionError`, as before.
- The new document is built from the fields of the two classes. A field that is stored in the database but that neither class lists is not copied, it is gone after the migration. List every field you want to keep in the old class.
- The new document is checked as the output class, so a value that does not fit gives the pydantic error. If a field has an alias, the output class needs `populate_by_name=True` in its `model_config`. A Document class with a field that is stored under `id` needs nothing: it reads each field by its alias and by its name. The row is stored under the alias, as a normal save stores it.
- Rows that a soft delete marked as deleted are migrated too and stay deleted: `_deleted_at` is not changed. After the migration `restore()` brings such a row back in the new shape.
- A class with `use_revision = True` is written without the revision check, and every row gets a new revision. A change that someone makes to a row while the migration runs is overwritten, so run such a migration when nobody writes to the collection, for example with the application stopped.
- Documents are written in batches. The default batch has 10000 documents. Change it with `@iterative_migration(batch_size=500)`. The size is an integer from 1, any other value raises `MigrationDefinitionError`. Batches are written one after the other, each as soon as it is full, so Beanie holds at most one batch of converted documents in memory.
- The hooks of the output class run, as they did in Beanie 2, but only the hooks of the event that really happens. Beanie writes each document with a replace by `_id`, so the `Replace` hooks of the output class run, `before_event(Replace)` for every document of a batch before the batch is written (a hook may change the document that is written) and `after_event(Replace)` for every document when the batch is written. See [Hooks of the output class](#hooks-of-the-output-class). Write `@iterative_migration(run_actions=False)` to write without any hook.
- A transaction is limited by MongoDB: 60 seconds by default and about 16 MB of changes (oplog entry). A big collection in one transaction fails with a transaction error even though the batches are small, because all batches belong to the same transaction. For a big collection run with `--no-use-transaction` and write the migration so that it is safe to run twice (a second run must give the same result), or split the work into several migration files.

### Hooks of the output class

A migration replaces each document, so the events are `ValidateOnSave` (first, as in a normal `replace`) and `Replace`, and nothing else:

| What the migration does | Hooks that run | Hooks that do not run |
| --- | --- | --- |
| Writes a converted document over the stored one | `before_event(ValidateOnSave)` and `after_event(ValidateOnSave)`, then `before_event(Replace)` and `after_event(Replace)`, once for each document | `Insert`, `Save`, `SaveChanges`, `Update`, `Delete` |
| Inserts a document (a free fall migration, `document.insert()`) | `Insert` hooks, by the normal rules of that call | |
| Deletes a document (a free fall migration, `document.delete()`) | `Delete` hooks, by the normal rules of that call | |

Only the iterative migration has `run_actions`. A free fall migration calls your own code, so the hooks run when you call a method that runs them, and you can pass `skip_actions` there. In an iterative migration `run_actions=False` is the way to skip the hooks, for example when a hook sends an email or writes an audit row that must not happen for a schema change.

A `Replace` hook that raises stops the migration. The documents of the batch are not written, and a run in a transaction changes nothing.

## Do anything: free fall migration

Use a free fall migration when you need full control, for example to fill a new field from other data. Your function gets a pymongo `session`. Use it in all calls, so the work is part of the migration.

```python
from beanie import Document, DocumentConfig
from beanie.migrations import free_fall_migration


class Note(Document):
    title: str
    slug: str = ""

    beanie_config = DocumentConfig(name="notes")


class Forward:
    @free_fall_migration(document_models=[Note])
    async def add_slug(self, session):
        async for note in Note.find_all(session=session):
            note.slug = note.title.lower()
            await note.save(session=session)


class Backward:
    @free_fall_migration(document_models=[Note])
    async def drop_slug(self, session):
        await Note.get_pymongo_collection().update_many(
            {}, {"$unset": {"slug": ""}}, session=session
        )
```

`document_models` lists the classes the function uses.

## Two classes on one collection

A migration in place reads the old shape through one class and writes the new shape through another class, both with the same `Settings.name`. Only the migration runner may set up two independent classes on one collection. Your own `init_beanie` with the same two classes raises `InitError`, so keep such pairs in the migration files.

For a simple change you do not need a pair. Use one class that holds both shapes, with every field that changes optional, and the migration fills in the new field:

```python
class Thing(Document):
    label: str | None = (
        None  # the old field, filled until the migration ran
    )
    title: str | None = None  # the new field

    beanie_config = DocumentConfig(name="things")


class Forward:
    @iterative_migration()
    async def label_to_title(
        self, input_document: Thing, output_document: Thing
    ):
        output_document.title = input_document.label
        output_document.label = None
```

The old field stays in the stored document as `null`; a pair of classes drops it.

## Run migrations

```shell
beanie migrations run --connection-string-env MONGO_URI --database shop --out migrations
```

This runs all migrations that have not run yet, oldest first.

| Option | Meaning |
|---|---|
| `--connection-string` | The MongoDB connection string. It shows in process lists, so prefer the next two. |
| `--connection-string-env` | The name of an environment variable that holds the connection string. |
| `--connection-string-file` | A file whose content is the connection string. |
| `--database` | The database name. |
| `--out` | The folder with the migrations. |
| `--forward` | Run forward. This is the default. |
| `--backward` | Run backward, undoing the latest migrations first. |
| `-d`, `--distance` | How many migrations to run. 0 means all. |
| `--allow-index-dropping`, `--forbid-index-dropping` | Allow or forbid dropping indexes that the classes of the migration do not declare. See [Index dropping](#index-dropping). |
| `--ignore-file` | Do not load this migration file for this run. Give the file name with the suffix, for example `20240101_init.py`. Repeat the option for more files. See [Ignore a file](#ignore-a-file). |
| `--use-transaction`, `--no-use-transaction` | Wrap each migration in a transaction, or do not. When neither is given, the variable `BEANIE_USE_TRANSACTION` and then `use_transaction` in `pyproject.toml` decide. The default is a transaction. See [Transactions](#transactions). |
| `--keys-file` | Path to a JSON file containing encryption keys for models with `Encrypted` fields. |
| `--keys-env` | Name of an environment variable holding JSON encryption keys for models with `Encrypted` fields. |

Examples:

```shell
beanie migrations run --connection-string-env MONGO_URI --database shop --out migrations --distance 1             # the next one only
beanie migrations run --connection-string-env MONGO_URI --database shop --out migrations --backward --distance 1  # undo the last one
beanie migrations run --connection-string-env MONGO_URI --database shop --out migrations --backward               # undo all of them
```

`beanie migrations new -n add_things --out migrations` refuses when `migrations` is missing: add `--create` to make it. The name may contain letters, digits and underscores only, because it becomes part of the file name.

The commands used to be `beanie migrate` and `beanie new-migration`. Those names still work, they are hidden from `beanie --help`, and they print a warning that says what to type instead. Change your scripts and CI to `beanie migrations run` and `beanie migrations new`.

Beanie keeps a record of the migrations in the collection `migrations_log` of the same database. Each entry records the **set of all currently applied migration file names** (in the order they were applied) as well as the most recently applied file.

Because Beanie tracks every applied file name rather than only a single latest pointer, out-of-order branch merges still work: if branch B adds `20261212_rename.py` and runs first, and branch A later merges `20261210_add_field.py`, the next forward run sees that `20261210_add_field.py` is not in the applied set and runs it without re-running `20261212_rename.py`. Forward runs execute all unapplied files in sorted file name order. Backward runs undo the most recently applied migrations first (in reverse applied order) and remove them from the applied set, so a later forward run can re-apply them cleanly.

Do not rename or delete a migration file that is currently applied. If any file in the applied set is missing from the folder, the command stops with an error that names it before running anything. Put the file back under its name.

## The migration file is a module of its own

Beanie loads each migration file as a module with a private name, `_beanie_migration_<random>_<file name>`. The name is made new for every load, so a file called `json.py` or `typing.py` never takes the place of the real module of that name.

The module stays in `sys.modules` after a good load, on purpose: the classes of the file resolve their annotations and their links through `sys.modules[cls.__module__]`, and they would fail to do it without the entry. If the file fails to load, Beanie removes its own entry and raises a `MigrationError`; nothing of the failed file is left behind. The entries of the files that loaded stay until the process ends, which is the life of the command.

The folder of your project is not added to the import path by the migration commands, except the current folder, which the `beanie` command adds (see `--root`). A migration that imports your own modules (`from shop.models import Product`) needs the project to be importable: run from the project root or set `PYTHONPATH` (see [Your project must be importable](../batteries/admin.md#your-project-must-be-importable)).

## Index dropping

A migration run only knows the classes in the migration files. With `--allow-index-dropping` it drops every index of the collections that these classes use and do not declare. That includes the indexes that the models of your application declare, if the migration classes do not list them. Without the flag nothing is dropped: the indexes of the migration classes are added and the others stay.

For example, the application made an index `app_idx` on a collection. A migration on that collection keeps `app_idx` on a normal run, and drops it with `--allow-index-dropping`. Use the flag only when the migration classes list every index that must stay, or when you want the application to make its indexes again afterwards (`init_beanie` makes the ones that are missing).

### Best practice

1. **Declare the final index state on the migration model.** Treat the migration's `Document` class as the complete, final index state for that collection: list every index that must exist after the migration finishes, not only the new one you are adding.

```python
from typing import Annotated

from beanie import Document, DocumentConfig
from beanie.fields import Indexed


class Order(Document):
    sku: Annotated[str, Indexed(unique=True)]
    status: Annotated[str, Indexed()]

    beanie_config = DocumentConfig(name="orders")
```

2. **List existing indexes before running `--allow-index-dropping`.** Inspect the collection's current indexes ahead of time so you can compare them with the migration model and see exactly which indexes will be dropped and which will be created:

```python
existing = await Order.get_pymongo_collection().index_information()
print(sorted(existing.keys()))
```

3. **Account for rebuild cost and drop-then-create order.** With `--allow-index-dropping`, Beanie drops undeclared indexes before creating new ones (drop-then-create). On a large collection, accidentally dropping an index that the application still needs forces `init_beanie` to rebuild it from scratch later, which can take a long time and add heavy I/O load on the server.

## Ignore a file

A migration that has run can stop importing, for example after a library upgrade removes a name it uses. The run then stops at that file, even though the file has nothing left to do. To bring the database forward anyway, leave the file out of this run:

```shell
beanie migrations run --connection-string-env MONGO_URI --database shop --out migrations --ignore-file 20230101_old.py
```

The file is not loaded at all, so it may be broken. It is not marked as applied or undone, and it is not run. The option skips loading the file, unlike tools that mark a migration as applied without running it. The next run without the option fails again if the file is still broken and is needed.

The rules:

- Going forward, you can ignore a file that is already applied. An unapplied file that has to run in this run cannot be ignored: the command stops with an error that names the file, nothing runs and the log does not move.
- Going backward, you can ignore a file outside the applied migrations that this run would undo. A file that has to be undone cannot be ignored.
- The name must belong to a file in the folder, with the suffix `.py` and without a folder part. Another name is an error that names it, and it is found before anything runs, also when the run has nothing to do.

Give the option more than once for more files. The same name twice counts once.

The same list can come from the setting `ignore_files` in `pyproject.toml` or from the variable `BEANIE_IGNORE_FILES` (names separated by commas, spaces around a name are cut off):

```toml
[tool.beanie.migrations]
ignore_files = ["20230101_old.py"]
```

```shell
BEANIE_IGNORE_FILES=20230101_old.py,20230102_other.py beanie migrations run --connection-string-env MONGO_URI --database shop --out migrations
```

Every run that ignores a file writes one warning to the `beanie` log (level WARNING; with no logging set up, Python prints it on the error stream), so a variable or a setting that stays in a deployment after the incident does not hide:

```text
Ignoring migration files: 20230101_old.py, 20230102_other.py (from the variable BEANIE_IGNORE_FILES). Ignored files are not run and not marked as applied or undone. Remove the variable BEANIE_IGNORE_FILES when they are no longer needed.
```

The names are sorted. The source is one of `the option --ignore-file`, `the setting ignore_files in pyproject.toml` and `the variable BEANIE_IGNORE_FILES`. The warning comes when the run starts, before the first migration, and also when the run has nothing to do. A run that is refused (an unknown name, or a file the run needs) writes the error and no warning. An empty list writes nothing.

The usual order applies: the option wins over the variable, and the variable wins over `pyproject.toml`. The lists are not merged, the first one that is set is the list, and the warning names only that source. A variable that is empty, or has only spaces and commas, counts as not set, and an empty item between commas is dropped. `ignore_files = []` ignores nothing. The setting must be a list of non-empty text values, otherwise the command stops before it connects, with an error that names `ignore_files`. An empty name (`--ignore-file ""`) is the same error.

## Transactions

By default every migration runs in a transaction, so a failed migration changes nothing. The record in `migrations_log` is written in the same transaction, so the data and the record are committed together: if the process stops, either both are saved or neither, and the next run does not apply the migration twice. Transactions need a MongoDB replica set or a sharded cluster. On a single server MongoDB answers `Transaction numbers are only allowed on a replica set member or mongos`. Add `--no-use-transaction` there, or set `BEANIE_USE_TRANSACTION=false`, or `use_transaction = false` in `[tool.beanie.migrations]` of `pyproject.toml`. The option wins over the variable, and the variable wins over the file. A failed migration may then leave the data half changed, so make a backup first. Without a transaction the data change is committed first and the record after it, so a stop between the two can still make the next run repeat that migration: write migrations that are safe to run twice.

## Concurrent runs and locking

Only one `beanie migrations run` (or `run_migrate`) process may run against a database at a time. Before executing any migration, Beanie atomically claims a single-document lease (`_id: "migration_run"`) in the `_beanie_migrations_lock` collection of the target database using MongoDB server time. This mutual exclusion works both with and without transactions, and on both replica sets and standalone servers.

- **Fail fast on contention:** If another process already holds a fresh lease, the second run stops immediately with `MigrationError` naming the active lease holder and a hint to wait for the active run to finish (or for the lease to expire if a previous process crashed). It does not run any migration and does not modify or delete the active holder's lease.
- **Heartbeat and clean release:** While migrations are running, a background heartbeat extends the lease automatically so long-running migrations are not taken over mid-flight. When the run finishes, or exits with an error, the runner stops the heartbeat and deletes the lease document only if it still owns it.
- **Automatic stale-lease recovery:** If a migration process crashes abruptly (for example `kill -9`), its heartbeat stops and the lease expires automatically after 60 seconds. The next run atomically takes over the expired lease without manual database cleanup.

## Settings in a file or in the environment

Instead of options, you can put the settings in `pyproject.toml`:

```toml
[tool.beanie.migrations]
connection_string = "mongodb://localhost:27017"
database = "shop"
out = "migrations"
distance = 1
direction = "FORWARD"
allow_index_dropping = false
use_transaction = true
ignore_files = []
```

The names of 2.2.0 still work and warn: the settings `connection_uri`, `database_name` and `path`, and the options `-uri` and `--connection-uri`, `-db` and `--database_name`, `-p` and `--path`. They are the same as `connection_string`, `database` and `out` (`--connection-string`, `--database`, `--out`). Give one spelling only: the main name together with an old one is an error. The connection string can also come from `--connection-string-env NAME` (a variable) or `--connection-string-file PATH` (a file, for secrets).

Or in environment variables. The connection string is read from `BEANIE_URI` (also `BEANIE_CONNECTION_URI`, `BEANIE_CONNECTION_STRING`, `BEANIE_MONGODB_DSN` and `BEANIE_MONGODB_URI`), the database name from `BEANIE_DB` (also `BEANIE_DB_NAME` and `BEANIE_DATABASE_NAME`), and the migrations folder from `BEANIE_OUT` (also `BEANIE_PATH` for backwards compatibility; `BEANIE_OUT` wins when both are set). Other settings use `BEANIE_` and the upper case name, such as `BEANIE_DISTANCE` and `BEANIE_DIRECTION`.

An option on the command line wins over the environment, and the environment wins over `pyproject.toml`. A value that is given counts even when it is `false` or `0`, so `--forbid-index-dropping` wins over `BEANIE_ALLOW_INDEX_DROPPING=true`. An empty variable counts as not set.

Yes or no settings read `true`, `1`, `yes`, `on` and `false`, `0`, `no`, `off` (any case). Any other text is an error that names the setting. The connection string, the database name and the path are required: when one is missing the command stops with a message that says where to set it, and `distance` must be a whole number.

## Run from Python

You can run migrations from your own code:

```python
from beanie.executors.migrate import MigrationSettings, run_migrate

settings = MigrationSettings(
    connection_string="mongodb://localhost:27017",
    database="shop",
    out="migrations",
    use_transaction=False,
)
await run_migrate(settings)
```
