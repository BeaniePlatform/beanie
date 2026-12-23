# Admin panel: your models

The panel shows your Beanie models, with the options you set on them. It needs `--models` (or `models=`): the collections that have no model are not shown. Part of the [admin panel](admin.md).

```python title="admin.py"
from beanie import Document, DocumentConfig
from beanie.platform.admin import AdminConfig, ModelAdmin, create_admin_app


class Product(Document):
    name: str
    price: float
    stock: int = 0

    beanie_config = DocumentConfig(name="products")


class ProductAdmin(ModelAdmin):
    model_label = "Products"
    document_label = "name"
    group = "Shop"
    list_display = ["name", "price", "stock"]
    ordering = ["-price"]
    search_fields = ["name"]
    list_filter = ["stock"]


app = create_admin_app(
    AdminConfig(key=key),
    uri="mongodb://localhost:27017/shop",
    models=[Product],
    registry={Product: ProductAdmin},
)
```

Or launch directly from the CLI on an existing models module (or generate models first with `beanie generate models`):

```shell
beanie admin --connection-string-env MONGODB_URI --models models.shop
```

![Beanie Admin overview and collections list (light theme)](../assets/screenshots/admin-overview-light.png#only-light)
![Beanie Admin overview and collections list (dark theme)](../assets/screenshots/admin-overview-dark.png#only-dark)

## A collection without a model is invisible

The panel works on the models you give it, and only on them. A collection that has no model class (a collection of the database that your models do not cover, a scratch import) is not listed, cannot be opened, read, written or exported, and a `$lookup` or `$unionWith` into it from a collection that has a model is refused with the hint to add its model. The panel, the assistant and the MCP server follow the same rule, because they read through the same data service.

Each time the panel connects to the database it says in the log which collections it skips (`collections without a model are not shown in shop: tmp_import (add their models to --models to see them)`, logger `beanie.platform.access`, a warning). The service collections of the panel and `system.*` are never named. The panel starts all the same.

Starting `beanie admin` without `--models` stops with a message that names both ways to make the models, `beanie generate models` and `beanie generate app`.

## Class names must differ

The panel and the assistant name a model by its class name. Two registered models with the same class name (in two modules, for two collections) stop the start with a `ModelAdminError` that names both model classes (`module.ClassName`) and says "Give the classes different names." A table `[collections.NAME]` in the config that matches no collection of the database and no model is logged as a warning, once for each such table, each time the panel connects to the database (`table [collections.Orders] matches no collection in shop`, logger `beanie.platform.access`); the panel starts all the same.

## From a database without models to models: `beanie generate`

The way from a database without models to the panel is the command that writes model code once:

```
beanie generate models --connection-string mongodb://localhost/shop --all --out models/shop.py
beanie generate app --connection-string mongodb://localhost/shop --all --out ./shop_app
```

Open the file and edit it: fix the names, add the indexes, mark the sensitive fields, choose a type where the sample was not sure. A field that became `Any` or a union carries a comment with what the sample saw, so you know what to decide:

```python
code: int | str  # sample: int, string
note: str | None = None  # present in 40%; sample: null, string
```

What the generator writes and how you wire it in:

- **References & hints**: A DBRef becomes a `Link` to the generated class. An `Any` or union field gets a sample comment (`# sample: int, string`), and a field whose name looks sensitive gets `# looks sensitive: mark it Annotated[str, Sensitive()]` above it - the generator never marks a field as sensitive on its own, so you decide and add the mark.
- **Registering models**: List the module in your config (`models = ["models.shop"]` or `--models models.shop`). The panel shows only the collections it covers, with soft delete, role rights, and model rules; collections you did not generate stay hidden.
- **Updating or scaffolding an app**: Re-run `beanie generate models --models models.shop` to append new collections without overwriting your edits, or run `beanie generate app --all --out ./shop_app` to scaffold a runnable FastAPI app (`models.py`, `admin.py`, and `app.py`, with optional `--mcp` and `--auth`).

### Why a generated file, and not models made at every start

The panel never makes models from a sample of the data. The models are a file in your repository: you read, review and version it like your own code; the structure changes only when you generate again (`beanie generate models --models models.shop` adds the new collections and leaves your code alone), so there is no silent drift, and two server processes cannot guess two different shapes from two random samples; you can fix names, add indexes, mark sensitive fields and choose a type where the sample was not sure; and the same file runs in the local, server and embedded run.

## Your models: `ModelAdmin`

`beanie admin` uses the default model views. To customize them with `ModelAdmin`, create your own app (for example with `beanie generate app`) and pass `registry` to `create_admin_app`.

Give the panel your documents and it shows what they declare (fields and types), checks every change against them, and applies the options you set.

```python
from beanie import Document, DocumentConfig
from beanie.platform.admin import AdminConfig, ModelAdmin, create_admin_app


class Product(Document):
    name: str
    price: float
    stock: int = 0

    beanie_config = DocumentConfig(name="products")


class ProductAdmin(ModelAdmin):
    model_label = "Products"  # (1)!
    document_label = "name"  # (2)!
    group = "Shop"
    list_display = ["name", "price", "stock"]  # (3)!
    ordering = ["-price"]
    search_fields = ["name"]
    list_filter = ["stock"]  # (4)!
    list_per_page = 50


app = create_admin_app(
    AdminConfig(key=key),
    uri=...,
    models=[Product],
    registry={Product: ProductAdmin},
)
```

1. Display label in the sidebar; defaults to the model class name.
2. Field used to identify a document in references, peeks, and headers.
3. Columns shown by default in Table view and CSV export.
4. Adds quick-filter chips for common values of the field.

![Beanie Admin document detail and Duplicate/Create dialog (light theme)](../assets/screenshots/admin-document-drawer-light.png#only-light)
![Beanie Admin document detail and Duplicate/Create dialog (dark theme)](../assets/screenshots/admin-document-drawer-dark.png#only-dark)

Without `registry`, a model gets the defaults. Models must be initialised with `init_beanie` by your code: the panel never does it, and a model that is not set up is refused at start-up with a hint. `beanie admin --models` does it for you, without touching indexes.

How field names and model inheritance work in `ModelAdmin`:

- **Field syntax**: Pass model attributes (`Product.name`, `-Product.price` for descending, `Product.address.city`) or strings. Unknown names fail at startup with a "did you mean" hint. Aliases and nested fields are resolved to stored names automatically.
- **Root and child models**: A root model and its subclasses share one page, so configure options on the root's `ModelAdmin` (which may name child fields, e.g. `list_display = ["name", "pack"]`). Passing two siblings without their common root, or registering a `ModelAdmin` on a child class instead of the page model, fails at startup with a hint.
- **Top-level `exclude`**: `exclude` accepts whole top-level fields (`Product.address`) because forms omit entire fields; nested paths (`Product.address.city`) fail at startup with a hint.

### Options

| Option | Meaning |
| --- | --- |
| `model_label`, `group`, `hidden` | The name in the side list, the heading it is under, and whether it is left out of the list (it still opens by address). |
| `document_label` | The field that names one document wherever a reference to it is shown (the table, the document page, the peek). Default: the first of `name`, `title`, `label`, `full_name`, `username`, `email` that the document has. A document without the field falls back to that list, then to its id. |
| `list_display` | The columns of the table. Default: the fields of the model. |
| `list_display_links` | The columns that link to the document. Default: the first one. |
| `ordering` | The default order: `-Product.price`, `"-price"`, or a pair `("price", -1)` (the direction is 1 or -1). Any other pair is an error with a hint. |
| `search_fields` | Fields the search box looks in (case-insensitive text). |
| `list_filter` | Fields that get a quick filter with their common values. |
| `list_per_page` | The page size. Default 20. |
| `fields`, `exclude` | What the document page shows and offers for editing. `exclude` takes whole top level fields. A field the page does not show has no pencil, and the in place save refuses it. A copy of a document (the Copy button) starts from every field the model declares, also the fields that `fields` or `exclude` hide, so the copy is a valid document; when some of them are hidden, the Copy page says so in a warning. |
| `fieldsets` | Order and headings of the document page: `[(heading_or_None, {"fields": [...]}), ...]`. Any other key in the dict is an error with a hint. |
| `actions` | Functions for the "with the selected" menu. |
| `run_hooks` | `False` (default) or `True`. Whether the hooks of the model run on every write the panel makes to it. See "Hooks and the panel". |
| `history_ttl` | `datetime.timedelta` or `Keep.FOREVER` (default `None`, which uses the global history retention). How long edit-log entries for this collection are kept. |

This set is stable. New options may be added in later versions, but an option that exists will not change its meaning. A name that is not one of these options (a typo such as `list_dispaly`, or an option that was removed) stops the start with a `ModelAdminError` that lists the options. This covers helper methods, `_private` constants and properties set on a `ModelAdmin` class too: they are refused, so put helpers in module-level functions (a function in `actions` is fine) and constants in module-level names.

What the panel checks, so a mistake in an option cannot open a door:

- A change of one document is checked by the model, the whole document as it would be stored: a broken field nobody touched refuses the edit, naming the field ("repair it first"), because the object is built and saved whole. A rule of the whole model (a `model_validator`) is judged when every field of the document passes its own rules, so a stored document that already breaks such a rule refuses an unrelated edit until it is repaired, and the error says which rule. While another field of the stored document is broken, pydantic does not run the rule, so it cannot be judged until that field is repaired. A write of many documents by query (below) runs no model validation, in the panel and in the MCP server alike.
- Fields that are not in the model cannot be changed, even by a hand-made request. The server checks again on every save. The panel has no read-only field: the roles are per collection, and a rule on single fields cannot be guaranteed against every update operator, so it is not offered.
- The rights of the role on a collection are the only border of the data: a model has no method that limits rows or rights per request, so the same collection scope applies across every page, tool, and MCP call. (Direct-access notebooks bypass role rights and rely on the notebook MongoDB login; see [notebook security](admin-notebook-security.md).)
- To restrict rows or fields for a role, grant a MongoDB view without them instead of the underlying collection. In embedded mode, `auth` runs on every request and can return a `Principal` with updated `AccessRole` objects (`select` and `exclude`) each time.
- In the local mode (`beanie admin` with no login) nobody can be limited, and the person who started the panel sees every row. The settings of the server (`mode`, `select_names`, `select_prefixes`, `exclude_names`, `exclude_prefixes`) still limit the owner. To check a rule, run the server mode or embed the panel in a site that knows its people.
- The schema of a collection is the one its model declares and is shared. Do not put secrets into field names or enum values.

### Hooks and the panel

The hooks of your model (`@before_event`, `@after_event`) are code of your application, so the panel does not run them unless you say so. One switch decides for every write the panel makes to a model, all or nothing: edit, edit in place, delete, restore and add.

```python
from beanie import Document, DocumentConfig
from beanie.platform.admin import ModelAdmin


class Invoice(Document):
    number: str
    total: float = 0

    beanie_config = DocumentConfig(
        name="invoices",
        use_state_management=True,
    )


class Note(Document):
    text: str

    beanie_config = DocumentConfig(name="notes")


class InvoiceAdmin(ModelAdmin):
    run_hooks = True
```

| `run_hooks` | Edit, edit in place, delete and restore of one document | Delete of many documents | Add |
| --- | --- | --- | --- |
| `False` (default) | by object, hooks skipped: the document is loaded, the values are assigned, and only the changed fields are written atomically under the guard filter without upserting (delete: `delete()`, restore: `restore()`); the model validates as its own settings say, a stale revision or changed guarded field gives the conflict page, no hook runs | by query: no hook runs and the model does not validate, the revision still moves | by object, hooks skipped: the model is built and validated, then inserted with `skip_actions_on`: no hook runs |
| `True` | by object, hooks run: the same calls, and the hooks of each call run | by object: each loaded document is deleted with its hooks | by object, hooks run: the model is built, validated and inserted; the `Insert` hooks run |

`run_hooks` decides only whether the hooks run. A change of one document is always written by object (so the model validates it and checks its revision); a delete or a restore goes by object only where the hooks must run, and by query everywhere else (so a stored document that no longer fits the model can still be deleted and restored).

- **Notice & edit log**: After each write, the banner reports the path taken (`"Saved by object: the hooks of the model were skipped"` or `"... the hooks of the model ran"`), and the edit log records the write path.
- **Atomic guarded writes**: Regardless of `use_state_management`, a single-document edit writes only the changed fields atomically under the guard filter and never upserts. Concurrent edits to unrelated fields and untouched stored keys are preserved; if the document was deleted or a guarded field changed since read, the save is refused instead of overwriting or re-inserting.
- **Hook events**: Hooks follow the model's state management setting - `SaveChanges` hooks run when `use_state_management` is on, and `Save` hooks run when it is off.
- **Error handling**: A hook failure, model validation error, or stale revision renders an error page with nothing lost. The hook's message text is never shown in the UI (only its kind); details go to the server log.
- **Removing fields**: By object, forms assign values and cannot remove a field - clear its value instead. The MCP server refuses field removal in the same words and hints to use `query` with `$unset`.
- **Per-collection isolation**: Turning `run_hooks` on for one model does not affect other models. `run_hooks` and `history_ttl` populate the same per-collection rule as `[collections.NAME]` in the config file (shared with [MCP server](mcp.md)); set them in `ModelAdmin` or in TOML, never both (setting both stops startup with a hint).

The assistant and the MCP server follow the same rule through the same code of the data service (`way` of the `change` tool): the way `object` always works, and it runs the hooks of the model only where `run_hooks` is on (`run_hooks = True` in the admin of the model); elsewhere the model is still built and validated, the hooks are skipped and the answer says so. The way `query` runs neither hooks nor model validation, wherever it is used.

A document that a soft delete marked has a **Restore** button (for a role that may delete) on its page. It brings the document back by object, as above (hooks skipped where `run_hooks` is off).

### Actions

```python
from beanie.platform.admin import ActionContext


async def mark_sold_out(ctx: ActionContext) -> str:
    """Mark as sold out."""  # (1)!
    result = await ctx.service.update(  # (2)!
        ctx.collection,
        {"_id": {"$in": ctx.ids}},  # (3)!
        {"$set": {"stock": 0}},
        many=True,
    )
    return f"{result.affected} products marked"


class ProductAdmin(ModelAdmin):
    actions = [mark_sold_out]
```

1. The first line of the docstring becomes the label in the **With selected** menu.
2. `ctx.service` is the caller's guarded data service, so role rights and policy limits apply.
3. `ctx.ids` holds at most `min(100, policy.max_limit)` IDs parsed through the model's declared `id` type.

How actions are validated, executed, and logged:

- **Context & typed IDs**: The first line of the docstring is the menu label. `ctx` receives the model, guarded `ctx.service` (enforcing the caller's mode and limits), the request, the username, and `ctx.ids` - at most `min(100, max_limit)` IDs parsed through the model's declared `id` type (`UUID`, `PydanticObjectId`, `int`, `str`, `Decimal`, or a custom type) rather than raw BSON. Any stored ID rejected by that type aborts before the action runs and displays why.
- **Permissions, confirmation & audit**: Actions require change permission, run only on existing documents, show a confirmation page first, and write an edit-log entry before starting.
- **Sync vs async**: Use `async def` if the action calls `await ctx.service` (runs on the event loop; decorated async functions using `functools.wraps` are also awaited). A plain `def` action runs in a worker thread so slow work does not block the panel, and cannot `await ctx.service`.
- **Unique names**: Actions are looked up by `__name__`. Lambdas, `functools.partial`, or two actions with the same name raise `ModelAdminError` at startup.
- **Return values & errors**: Returning a string shows that text on the page; any other return value (such as `ctx.service.update(...)`) hides the object and displays `"Done on N documents."` if it has an `affected` attribute (which is also recorded in the edit log), or `"Ran on N selected documents."` otherwise. If the action raises a log error mid-run, the page warns `"some documents may have changed"`; it says `"Nothing was changed"` only when the log entry could not be opened.

**UUID ids stored by an old client.** The panel finds a UUID `_id` stored as the standard binary (BSON subtype 4). A UUID that an old client wrote in the legacy form (subtype 3, the byte order of the Java, C# or Python legacy representations) is not matched by a filter, a link or the ticked ids of an action: the panel does not guess the legacy byte order. To bring such rows in, read them once with a client whose `uuidRepresentation` is the legacy one that wrote them (`"pythonLegacy"`, `"javaLegacy"` or `"csharpLegacy"`), and write each one back as the standard binary with `bson.Binary.from_uuid(value)` (a new document with the new `_id`, then delete the old one: an `_id` cannot be changed in place).

