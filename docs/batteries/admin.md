# Admin panel

The admin panel is a web page for looking at your MongoDB database and, if you allow it, changing it. It shows collections, documents, schemas, indexes and statistics, runs queries, edits documents, analyses data with Frame, and has a notebook for Python. It shows your Beanie models, with the options you set on them.

It is a small FastAPI application. You can run it with one command on your own machine, run it as a shared server with logins, or mount it inside your own site.

## Installation

```shell
pip install --pre "beanie[admin]>=3.0.0b1"
```

## Quick start: define your admin app

Define a `ModelAdmin` class for each Beanie `Document` you want to customize and pass `models` and `registry` to `create_admin_app` (or launch zero-config from the CLI / `beanie.toml` without writing `ModelAdmin` classes):

=== "Python (`admin.py`)"

    ```python title="admin.py"
    from beanie import Document
    from beanie.platform.admin import (
        AdminConfig,
        ModelAdmin,
        create_admin_app,
    )


    class Product(Document):
        name: str
        price: float
        stock: int = 0

        class Settings:
            name = "products"


    class Order(Document):
        number: str
        total: float

        class Settings:
            name = "orders"


    class ProductAdmin(ModelAdmin):
        group = "Shop"
        list_display = [Product.name, Product.price, Product.stock]
        ordering = [-Product.price]
        search_fields = [Product.name]
        list_filter = [Product.stock]


    app = create_admin_app(
        AdminConfig(),
        uri="mongodb://localhost:27017/mydb",
        models=[Product, Order],
        registry={Product: ProductAdmin},
    )
    ```

    Run it with Uvicorn:

    ```shell
    uvicorn admin:app --host 127.0.0.1 --port 8080
    ```

    See [Your models](admin-models.md) for custom actions, `run_hooks`, `fieldsets` / `exclude`, and scaffolding models from an existing database with `beanie generate`.

=== "CLI (zero-config)"

    Run directly against a models module without writing `ModelAdmin` classes:

    ```shell
    beanie admin --connection-string mongodb://localhost:27017/mydb --models myapp.models
    ```

=== "beanie.toml"

    ```toml title="beanie.toml"
    connection_string = "mongodb://localhost:27017/mydb"
    models = ["myapp.models"]

    [admin]
    mode = "full"
    ```

    ```shell
    beanie admin --config beanie.toml
    ```

=== "No Beanie yet (generate app)"

    No Beanie models in your project yet? Scaffold a complete starter app (`models.py`, `admin.py` with inferred `ModelAdmin` classes, and `app.py`) directly from your existing MongoDB database, then launch it:

    ```shell
    # 1. Inspect the database and generate a runnable admin app
    beanie generate app --connection-string mongodb://localhost:27017/mydb --all --out ./shop_app

    # 2. Launch the generated app (admin panel included)
    uvicorn shop_app.app:app --reload
    ```

    Add `--mcp` and `--auth` to include MCP server mounting and auth scaffolding, or run `beanie generate models` if you only want `Document` classes (see [inspect, generate and diff](../odm/inspect-generate-diff.md#beanie-generate-app)).

!!! note "`--models` is required"
    The panel only shows collections that have a Beanie model. If your database does not have models yet, scaffold them once with `beanie generate models` or `beanie generate app` (see [Your models](admin-models.md#from-a-database-without-models-to-models-beanie-generate)).

The command prints an address with a start key:

```
Beanie admin: http://127.0.0.1:8080/?key=...
Stop with Ctrl+C. The address works only with this key.
```

The key is 32 random bytes, made at each start. The panel never runs without a key: if you start it from Python with `AdminConfig()` and no `key`, it makes one and prints it to the console as `?key=...` to add to the address, the way Jupyter does with its token. A key that you give yourself (`AdminConfig(key=...)`) must not be empty. A request with an empty cookie is refused whatever the key is. `AdminConfig(run=...)` takes `RunMode.LOCAL`, `RunMode.SERVER` or `RunMode.EMBEDDED` (`from beanie.platform.access import RunMode`); anything else, also the text `"server"`, is an error at start, not a silent fall back to the local mode. In a config file the word stays `run = "server"`.

Open that address. Only a browser that was given the key can use the panel, and the panel answers to loopback names only (`127.0.0.1`, `localhost`, `::1`). There is one person, with no login. Add `--open` to open the browser for you.

![Beanie Admin overview and collections list (light theme)](../assets/screenshots/admin-overview-light.png#only-light)
![Beanie Admin overview and collections list (dark theme)](../assets/screenshots/admin-overview-dark.png#only-dark)

Open any collection to browse documents and edit fields in place with a yellow highlight and Save bar:

![Collection browse view with inline edit highlight and Save bar (light theme)](../assets/screenshots/admin-inline-edit-light.png#only-light)
![Collection browse view with inline edit highlight and Save bar (dark theme)](../assets/screenshots/admin-inline-edit-dark.png#only-dark)

Useful options:

| Option | What it does |
| --- | --- |
| `--mode read-only`, `no-delete` or `full` | The most the panel may do. The default is `full` (the panel is for people who edit data); `beanie mcp` starts from `read-only` instead, because a language model is the one asking. Use `read-only` to look without any risk. What your database user may do lowers it further. |
| `--database NAME` | The database, if it is not in the connection string. |
| `--models MODULE` | Show and check your Beanie models. Required, repeatable. A collection without a model is not shown. |
| `--port`, `--host` | Where to listen. The local mode accepts loopback only. |
| `--config FILE` | Read the settings from a TOML file (see [the config file](admin-config.md#the-config-file)). Everything else, such as the notebook, the assistant, TLS and the service collection, is set in that file. |

### Your project must be importable

`--models` imports your module by name, so the folder of your project must be on the import path. The commands that load models (`beanie admin`, `beanie mcp`, `beanie diff`, `beanie sensitive`, `beanie compat`, `beanie embedding-worker` and the notebook) do not search for it. Do one of these:

- run the command from the root of the project, the folder that holds the package (`shop/` for `--models shop.models`);
- set `PYTHONPATH` to that folder;
- give the folder to the `beanie` command: `beanie --root ./shop-project admin --models shop.models`. The option is a part of the command line only. It puts the folder on the import path once, at the start, and the default is the current folder. It does not exist when you call `load_models` or `collect_models` from Python: there the folder must already be importable.

When the module cannot be found, the command stops with a text that names the module and the three ways:

```text
could not import 'shop.models': No module named 'shop'. Run from the project root, set PYTHONPATH, or pass --root to the beanie command.
```

A module that exists but fails inside (an import of a missing package in your own code) keeps its own message, without this hint.

The connection string can also come from the environment or a file (`--connection-string-env`, `--connection-string-file`), so it does not show in your shell history.

The panel only looks until you change something - it never creates collections or indexes by looking.

- **Edit log storage**: In server and embedded modes, the first edit creates `_beanie_admin_journal` (named after the service collection). In local mode, the edit log lives in memory only: nothing is written to your database, the History tab and assistant (Write and Auto) work as usual, and the log is lost when the panel stops.
- **Not a backup**: The log records who changed what, never field values. Single-document edits and single-document deletes keep only the field names, so a delete cannot be undone from the log. Multi-document deletes keep only the filter, the count, and up to 1000 IDs. Keep database backups if you need to restore deleted data.
- **Soft delete**: When a model has soft delete, deleting only marks documents (`_deleted_at`) and hides them from lists. Use the **Show deleted** switch to view them, or delete a document permanently from the delete window (see [Soft delete](admin-data.md#soft-delete)). Models without soft delete delete for real.
- **Soft-delete counts**: For soft-delete models, counts in the side list and list header are exact (excluding marked documents) and run with a filter. On very large collections, the count is hidden if it takes longer than the policy time limit; an index on `_deleted_at` keeps it fast.

## Where to read next

| You want to | Page |
| --- | --- |
| Run one panel for a team, with logins, roles and tokens, or mount it inside your own site | [Server mode and your site](admin-server.md) |
| Set up `beanie-admin.toml`, CLI flags, TLS/proxy settings, and operational limits | [Configuration file & flags](admin-config.md) |
| Look at documents, change a field in place, delete and bring back, run queries, save them, analyse with Frame | [Documents, queries and analysis](admin-data.md) |
| Show your Beanie models with options (`ModelAdmin`), and what happens to a collection without a model | [Your models](admin-models.md) |
| Run Python on your data | [The notebook](admin-notebook.md), [modes and security](admin-notebook-security.md), [container setup](admin-notebook-container.md) |
| Keep a field from a role | [Sensitive fields](admin.md#sensitive-fields) |
| Ask questions about the data in plain words, keep provider keys | [The assistant and keys](admin-assistant.md) |

## Accessibility and themes

The admin panel follows your system light or dark theme automatically and includes a Theme button to switch manually, with full keyboard navigation, semantic landmarks, and visible focus indicators across every screen. Both themes meet WCAG 2.1 AA contrast guidelines for text, interactive controls, and charts, and never rely on color alone to convey state.

![Document detail view with Duplicate dialog and field type badges (light theme)](../assets/screenshots/admin-document-drawer-light.png#only-light)
![Document detail view with Duplicate dialog and field type badges (dark theme)](../assets/screenshots/admin-document-drawer-dark.png#only-dark)

## Sensitive fields

A field of type `Sensitive[T]` protects the object: its value stays out of `repr`, `str`, logs and dumps. It does not change what the panel shows. A role that may read a collection reads all the fields of its documents, as they are. There is no "show sensitive" button and no right to reveal a field.

To keep a field from a role, give the role a view of the collection without that field (a MongoDB view, for example one that `$project`s the password away) and grant the role the view, not the collection. A view is a unit of access like a collection: the panel and the rights of a role treat its name as the name of a collection.

When you make or change a role on a collection that has `Sensitive[T]` fields, the role form says so, one notice for each such collection with its list of fields. The same text is printed by `beanie admin role create --models MODULE`.
