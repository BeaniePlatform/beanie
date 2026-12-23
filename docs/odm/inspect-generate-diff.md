# Read a live database: `inspect`, `generate` and `diff`

Three commands of `beanie` read the structure of a database that already has data. They only **read**: none of them writes to the database, creates an index or a collection.

```shell title="Inspect, generate, and diff in three commands"
# 1. Inspect live collections to a JSON schema
beanie inspect --connection-string-env MONGODB_URI --database shop --out shop.schema.json

# 2. Generate Beanie Document models (or a full FastAPI app with `generate app`)
beanie generate models --connection-string-env MONGODB_URI --database shop --all --out models/shop.py

# 3. Check whether your models still match the live data
beanie diff --connection-string-env MONGODB_URI --database shop --models models.shop
```

| Command | What it does |
|---|---|
| `beanie inspect` | Reads the collections of a database (a sample of the documents, the indexes, the validator) and prints what it found as a JSON schema |
| `beanie generate models` | Writes Beanie model classes (and `DOCUMENT_MODELS`) for the collections, from the database or from a schema that `inspect` saved |
| `beanie generate app` | Writes a runnable Beanie application folder (`models.py`, `admin.py`, `app.py`) with optional `--mcp` and `--auth` |
| `beanie diff` | Compares your Beanie models with what the data really looks like, and lists the differences |

All three take the same connection options and the same choice of collections, described first. The commands are in the [list of all `beanie` commands](../project/commands.md), with the exit codes.

## Connect and choose

The connection string comes from `--connection-string` (visible in the process list, so prefer the next two), `--connection-string-env NAME` (the name of an environment variable) or `--connection-string-file PATH`; if none is given, from `BEANIE_URI` and its aliases. These three flags are mutually exclusive: passing more than one raises a usage error. On non-Windows systems, `--connection-string-file` refuses files readable by group or others (`chmod 600 PATH`). The database comes from `--database`, then `BEANIE_DB` (also `BEANIE_DB_NAME` and `BEANIE_DATABASE_NAME`), then the database named in the connection string. A missing connection string or database stops the command with one line that says what to give. `--connect-timeout-ms` (default 10000) is how long to wait for the server.

| Option | Meaning |
|---|---|
| `-c`, `--collection NAME` | Take only this exact collection name. Repeatable |
| `--collection-prefix PREFIX` | Take every collection whose name starts with this prefix. Repeatable |
| `--exclude NAME` | Leave this exact collection name out. Repeatable |
| `--exclude-prefix PREFIX` | Leave out every collection whose name starts with this prefix. Repeatable |
| `--strategy` | Which documents are read: `sample` (default, random documents), `head` (the first ones in natural order), `recent` (the ones with the highest `_id`) or `full` (all of them, up to `--max-documents`) |
| `--sample N` | How many documents for `sample`, `head` and `recent`. Default 1000 |
| `--max-documents N` | The most documents `--strategy full` reads |
| `--max-time-ms N` | The time limit of every read. Default 15000 |
| `--ignore-validator` | A collection that has a `$jsonSchema` validator is described from the validator. With this flag the documents are read instead |

A sample is a guess: a field that is in 3 of 1000 documents may not be in the sample. For a collection that matters, read it with `--strategy full`.

## `beanie inspect`

```shell
beanie inspect --connection-string-env MONGODB_URI --database shop --out shop.schema.json
```

It prints the schema as JSON on standard output, or writes it to the file of `--out`. A file that exists is not replaced unless you add `--force`. After `--out` the command says `wrote shop.schema.json` on standard error. The schema holds, for each collection, its kind (collection or view), its indexes, its validator, the type of `_id`, the fields with their types, how often each is present, whether it can be null, the values of a field that looks like an enumeration, and notes such as a collection that could not be read (its `error` field says why; the other collections are still read).

Save the schema to compare later, or give it to `generate` and `diff` with `--schema FILE`, so they need no connection.

## `beanie generate`

`beanie generate` has two subcommands: `beanie generate models` writes a models module, and `beanie generate app` writes a runnable FastAPI application folder (`models.py`, `admin.py`, `app.py`).

=== "beanie generate models"

    ```shell title="Generate models"
    beanie generate models --connection-string-env MONGODB_URI --database shop --all --out models/shop.py
    ```

=== "beanie generate app"

    ```shell title="Generate runnable app"
    beanie generate app --connection-string-env MONGODB_URI --database shop --all --out ./shop_app --mcp --auth
    ```

Both subcommands require at least one `--collection`, `--collection-prefix`, or `--all` (otherwise they stop with "give at least one --collection or --collection-prefix, or use --all"). The types, optional fields, and enumerations are inferred from the sample; where the sample was not sure, the field has a comment with what it saw. [Your models](../batteries/admin-models.md#from-a-database-without-models-to-models-beanie-generate) shows the code it writes and what to check in it.

### `beanie generate models`

Writes `Document` classes and a `DOCUMENT_MODELS` list. Choose one output target:

| Option | The code goes to |
|---|---|
| `--stdout` | standard output (default) |
| `--out FILE` | the given file |
| `--models myapp.models` | the file of that module, found from the current folder (`myapp/models.py`, or `myapp/models/__init__.py` when that exists) |

If the file does not exist, it is created. If it exists, it is **extended**: Beanie adds the classes of collections that have none yet and leaves everything you wrote alone. A class that is already in the file is never rewritten. The command says what it did on standard error: `models/shop.py: added Orders; already defined, left alone: Customers`. A file that is not valid Python is not touched, and the command says so.

- `--dry-run` prints the code and writes nothing.
- `--enums` turns a field that looks like an enumeration (a text field with at most 12 different values, each at most 40 characters, seen in at least 50 documents) into an `Enum` class.
- `--schema FILE` generates from a schema saved by `inspect`, with no connection.
- A collection with no documents gets a class with no fields, and a warning says so.
- A view is not generated yet. If every collection that matches a name is a view, the command stops and says so.

### `beanie generate app`

Writes a self-contained runnable FastAPI application folder containing `models.py` (`Document` classes + `DOCUMENT_MODELS`), `admin.py` (inferred `ModelAdmin` subclasses), and `app.py` (a runnable `uvicorn` FastAPI app mounting the admin panel, and optionally MCP and Auth).

| Option | Default | Meaning |
|---|---|---|
| `--out DIR` | `beanie_app` | Output directory for `models.py`, `admin.py`, and `app.py`. Refuses to overwrite existing files unless `--force` is passed. |
| `--force` | `False` | Overwrite existing files in `--out`. |
| `--dry-run` | `False` | Preview the files that would be written without creating or modifying anything on disk. |
| `--enums` | `False` | Generate `Enum` classes for enum-like string fields. |
| `--mcp` / `--no-mcp` | `False` | Include MCP server mounting in `app.py`. |
| `--auth` / `--no-auth` | `False` | Include authentication scaffolding in `app.py`. |
| `--all` | `False` | Include all collections (alternative to `--collection` / `--collection-prefix`). |
| `--schema FILE` | `None` | Generate from a schema JSON file saved by `beanie inspect`, with no database connection. |

Unlike `beanie generate models`, `beanie generate app` does not accept `--stdout` or `--models` and does not merge into existing files. Run the generated app with `uvicorn shop_app.app:app --reload`.

## `beanie diff`

`diff` answers the question "do my models still fit my data?" It loads your models, reads the documents of their collections (always the documents, as if `--ignore-validator` were given: the point is to find documents your models could not load) and compares the two.

```shell
beanie diff --connection-string-env MONGODB_URI --database shop --models shop.models
```

```text title="beanie diff output" hl_lines="2 3"
products
  error   price: required, but present in only 67% of documents  [required_missing]  # (1)!
  error   price: the data has string but the schema expects double  [type_mismatch]  # (2)!

2 errors, 0 warnings, 0 info
```

1. `required_missing`: the model declares `price` without a default, so loading the remaining 33% of documents will raise `StoredDataError`.
2. `type_mismatch`: some stored documents hold a BSON string where the model expects a number (`float`).

When nothing differs it prints `No differences found.`

`--models` is required and may be given more than once. The project must be importable, see [Your project must be importable](../batteries/admin.md#your-project-must-be-importable). Only the collections of those models are compared; `--collection`, `--collection-prefix`, `--exclude`, and `--exclude-prefix` narrow them further. With `--all-collections` the collections that no model covers are listed as well. With `--schema FILE` the models are compared with a saved schema instead of the live database.

`--format json` prints the same report for a script: `{"summary": {"error": 2, "warning": 0, "info": 0}, "items": [{"collection", "path", "kind", "severity", "message"}]}`.

### What it reports

| Kind | Severity | When |
|---|---|---|
| `field_missing` | error when the model requires the field, otherwise info | the model has a field the data never has |
| `field_unexpected` | warning | the data has a field the model does not define |
| `required_missing` | error | the model requires a field that some documents lack |
| `null_unexpected` | error | the data holds `null` where the model does not allow it |
| `type_mismatch` | error | the data holds a type the model does not accept |
| `id_type_mismatch` | error | the `_id` values are of another type than the model's `id` |
| `enum_mismatch` | error | the data holds values outside the values the field allows |
| `enum_value` | warning | the data holds values the model's enumeration does not list |
| `shape_mismatch` | warning | the data holds a map with many varying keys where the model has fixed fields |
| `index_missing` | warning | an index the model declares is not in the database |
| `index_changed` | warning | an index of that name exists with other keys or options |
| `index_unexpected` | info | the database has an index the model does not declare |
| `validator_changed` | warning | the collection has no validator, or not the one `init_beanie` writes |
| `collection_missing` | warning | the model's collection is not in the database |
| `collection_unexpected` | info | the database has a collection no model covers (with `--all-collections`) |
| `collection_empty` | info | the collection has no documents, so nothing was compared |
| `inspection_failed` | error | the collection could not be read |

### The exit code

`--fail-on` says how serious a finding must be to make the command fail: `error` (the default), `warning`, `info` or `never`. When a finding is at least that serious the exit code is **1**; otherwise it is 0. Use it in a CI job:

```shell
beanie diff --models shop.models --fail-on warning
```

The report is printed in every case. A wrong command line (a module that cannot be imported, no model that matches the collections you chose, a database that cannot be reached) is not a finding: the command stops with `Error: ...` and the exit code 1 as well, with nothing printed on standard output.

## A sample is a sample

`inspect`, `generate` and `diff` judge the data by the documents they read. Rare shapes can be missed, and `diff` cannot tell you about a document it did not read. For a result you must rely on, use `--strategy full`; a big collection needs `--max-documents` and `--max-time-ms` to bound the cost.
