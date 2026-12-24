# Queries, Writes & Saved Queries

This guide covers how MCP clients read data (MongoDB pipelines, Frame code, and recipes), inspect your models, manage saved queries, and write changes safely.

For installation, local quick start, and client setup, see [Overview & Quick Start](mcp.md). For rights, `[policy]` limits, audit journaling, and shared HTTP server mode, see [Server Mode, Roles & Config](mcp-server.md).

## Querying data

How `query` options combine:

- A saved query keeps its pipeline; `limit` and `show` apply on top of a saved query, recipe, or `code` alike.
- Combining `pipeline` with `code`, `recipe`, or `saved` is refused because those already define the full query.

### The shape of a query

A query is an object with these keys, and no others (an unknown key is refused and the closest one is named):

| Key | What it is |
| --- | --- |
| `collection` | The name of the collection to read. Required, text. |
| `pipeline` | The list of stages. Each stage is an object with exactly one key (`{"$match": {...}}`). Default: no stages. |
| `limit` | The most rows to return: a whole number from 1 to 9223372036854775807. The policy still clamps it (`default_limit` when it is left out, `max_limit` at most). |
| `show` | How the client should draw the answer: `{"as": "table"}`, `{"as": "documents"}`, or `{"as": "bars"}` / `{"as": "line"}` with the field names `x` and `y`. A hint for the client; it changes no row. |

A pipeline may nest objects and lists at most 100 levels deep (the nesting limit of a BSON document), and a whole number outside the range of a 64-bit integer is refused (write a decimal such as `1e30` instead). The collections that stages join to are read too.

The Frame code shown under `python` carries the `limit` of the query as a last `.limit(n)` step, so copying the text into a program returns the same number of rows. It does not carry `show`, which is a hint for drawing and not a step, and it does not carry `default_limit` or `max_limit` of the policy, which a program does not have.

### The limits of the code form

The code in `code` is refused before it is read when it is longer than 4,000 characters, and while it is read when it has more than 600 syntax nodes, nests calls and terms more than 24 levels, or takes more than 2 seconds. A text that is too long is refused with its length and the limit, one that takes too long with the 2 seconds, and one with too many nodes or too much nesting with the one message "the code is too large or too deep"; every hint asks for a smaller piece of code. The steps that `describe` lists for the topic `code` are the public steps of `Frame`, except `raw_stage` (never allowed), `explain`, `clear_sort`, `head` and `tail`.

### The recipes

A recipe is a query with holes. Every recipe takes `collection`; the arguments below are given in `args`. A `collection` and a `field` are non-empty text without a leading `$`; a number is a whole number from 1.

| Recipe | Arguments (default) |
| --- | --- |
| `top_values` | `field`, `n` (10) |
| `distinct_count` | `field` |
| `duplicates` | `field`, `n` (20) |
| `histogram` | `field`, `buckets` (10) |
| `missing_rate` | `field` |
| `numeric_summary` | `field` |
| `percentiles` | `field` |
| `per_period` | `field`, `unit` (`month`) |
| `recent` | `field`, `n` (10) |
| `sample_docs` | `n` (5), no `field` |
| `type_mix` | `field` |

`unit` is one of `year`, `quarter`, `month`, `week`, `day`, `hour`, `minute` or `second`. An argument that is missing, unknown or of the wrong kind is refused with a hint.

### What a query costs

The server inspects the query plan before execution, and `plan_only` (Explain on the Query page) returns the cost without running the query. The response includes a `cost` object:

| Field | Meaning |
| --- | --- |
| `scan` | `"collection"` (full scan), `"index"` (index used), or `"unknown"`. |
| `indexes` | Names of indexes used by the plan. |
| `documents` | Document count (for soft-delete models, excludes marked rows unless `with_deleted` is set). |
| `expensive` | `true` on a full collection scan with at least `scan_warn_docs` documents (100,000 by default). |
| `warnings` | Present when `expensive` is `true`, listing existing indexes to filter on. |

When `max_scan_docs` is set and a full scan exceeds it, the query is refused with `PolicyError`: `"the query reads all N documents of 'orders', more than the M this policy allows for a full scan"`, with a hint naming available indexes.

### How a read goes through the models

Every read (`query`, counts, `distinct`, `explain`, and panel side-list counts) runs as a Beanie query on the collection's model in the server's database, following the model's rules rather than a second rule set:

- Rows come back as stored (undeclared fields are preserved; values are not decoded into model instances), and the model cache is never used.
- Soft-delete models hide marked documents by default (`with_deleted: true` includes them).
- Class-family collections (`Settings.is_root` and its subclasses) show documents of every known class in the family, excluding documents with unknown class IDs - including inside `$lookup`, `$unionWith`, and `$graphLookup`.

### The type of `_id`

A filter, a jump by id or a link carries the id as text. The data service turns the text into the id type its model declares (`id: int`, `id: UUID`, `id: str`, `PydanticObjectId`). When the model names no single type (a union of types), the guess that is documented here applies: a text of 24 hex digits is an ObjectId, and any other text stays text. The same applies to `beanie admin` (the jump box and the links) and to the tools of `beanie mcp`. A UUID `_id` or field is returned as its 36 character text (`00000000-0000-0000-0000-00000000004d`), and that text works as a filter again, also when the database client has no `uuidRepresentation`.


### What the models say

With `models`, the `models` topic of `describe` shows your application as written in code, not just as stored in MongoDB. Without a `model` argument, it lists every model the caller may use with its collection, class docstring, and hook names (the database overview `describe` without a topic points here rather than repeating it).

Models whose collections do not exist in MongoDB yet still appear with `state: "collection: not created yet"` and work across tools: `describe` (`collection` topic) reports fields and `documents: 0`, `query` (`code`) returns an empty result, and `saved` can save queries against them. Pass `model` to inspect one model:

```json describe-models
{"topic": "models", "model": "Shop"}
```

The response is built live from the model classes on every call and includes:

- **Fields & docstring:** each field's type, required flag, plain-data default (`None`, bool, number, string, or list/dict of those - non-plain defaults appear as their type like `<Badge>` without running model code), `description`, constraints (`ge=1`, `min_length=2`), and `sensitive: true` for `Sensitive[T]` (defaults hidden). The docstring is the class's own, never inherited.
- **Links:** target model and link kind. A link to a closed model renders as `{"to": null, "readable": false}` with type `Link` so closed names never leak; `Frame(Model)` on a model with a closed link is refused (use `frame("name")` instead).
- **Indexes & search indexes:** declared `indexes` and `search_indexes` (kind and definition).
- **Hooks:** name, direction (`BEFORE`/`AFTER`), events, and docstring read from the model registry without executing anything. Unreadable/unnamed hooks appear as `available: false`.

Models for collections the caller may not use are omitted from the list and refused as unknown names.

## Saved queries

Saved query limits and closed-collection rules:

- **Per-user cap (100):** each person keeps at most 100 saved queries. The 101st fails with `MalformedQueryError` ("you keep 100 saved queries, the most there can be is 100") and a hint to delete one. Overwriting an existing name you own is always allowed. Because `saved` is available in every mode (including read-only tokens), this cap prevents filling the saved-queries collection.
- **Ownership in server mode:** non-administrators read only their own saved queries (and unowned ones) from `<service_collection>_saved_queries`; administrators read all of them.
- **Closed collections:** A saved query that reads or writes a collection you may not use is not listed, shown, deleted or run, and cannot be saved: each returns a not-found error (`no saved query 'x'` or `there is no collection 'x'`) so closed collections are never disclosed. A join inside the pipeline and the target of `$out` or `$merge` count like the main collection.
- **Write stages & name collisions:** A query with a write stage (`$out`, `$merge`) is never saved: it is refused with "queries only read". Saving a name that one of your own queries on such a collection still holds is refused with "the name 'x' cannot be used"; choose another name.

### The address of a saved query

A saved query is named by 1 to 64 letters, digits, dots, dashes or underscores. When several owners keep the same name, an administrator writes `owner/name`: the owner is the id of the person, or, when no id matches, the name of the person. A query with no owner is `-/name`. The whole address is at most 300 characters; any other text is refused with a short message that does not repeat it. A hint that lists saved queries names at most 20 of them and counts the rest ("... and K more").

### Saved queries: what goes wrong, and the error you get

| What happened | Error |
|---|---|
| the name, owner or query of a saved query is not usable; a value in the query is not JSON; a file given to `loads` has the wrong shape | `MalformedQueryError` with a hint; `error.path` says where (`pipeline[0].$match.at.$gt`, `queries[3]`) |
| the database that keeps the queries cannot be read or written (unreachable, a timeout, no right to write the service collection) | `QueryStoreUnavailableError` (an `ExternalError`) with a hint. A save or a delete reads first and raises it; a plain read keeps the queries it knows and logs a warning |
| a bug in the code of a backing you wrote | the error itself (for example `TypeError`), not turned into one of the above |

A delete goes to the document the read found, by its stored id (its stored id, not an address built from the owner and the name). A read, a save and a delete of one store never overlap, so a slow read cannot bring back a query that was just deleted or hide one that was just saved.

A request that is refused is still an answer. It says why and what to try instead, so the client can correct itself.

## Soft delete

When the server knows your models (`--models`), a model with soft delete is treated the way the model treats it. The `change` tool with the step `delete` only marks the documents as deleted (`_deleted_at`), and the `query` tool leaves the marked documents out. Two switches change that, both are arguments of the tool: `hard: true` on a delete removes the documents for good (the marked ones too), and `with_deleted: true` on a query also shows the marked documents. An update does not touch a marked document. The step `restore` brings marked documents back (it empties `_deleted_at` and renews the revision); it needs the right Delete.

```json
{"way": "query", "step": "delete", "collection": "orders", "filter": {"_id": "..."}, "expected_count": 1}
{"way": "query", "step": "delete", "collection": "orders", "filter": {"_id": "..."}, "hard": true}
{"way": "query", "step": "restore", "collection": "orders", "filter": {"_id": "..."}, "expected_count": 1}
{"collection": "orders", "pipeline": [], "with_deleted": true}
```

A soft delete is a delete: an update that sets or clears `_deleted_at` needs the delete right too. A real delete with `hard: true` of a soft delete collection is off until the server is started with `allow_hard_delete = true` (in `[policy]`); then the same right Delete is enough. In a class family whose classes disagree on `use_soft_delete`, a delete without `hard` is refused when the filter reaches documents it cannot treat as asked. In a soft delete collection (the root uses soft delete) these are the documents of a class without soft delete, by query and by object. In a collection whose root does not use soft delete these are the documents of a class with soft delete by query; by object they are marked. Removing for good documents that a soft delete only marks needs `allow_hard_delete`. A `$lookup`, `$unionWith` or `$graphLookup` into a soft delete collection leaves its marked documents out as well, unless the query asks for `with_deleted`.

A collection without a model cannot be written, so there is nothing to delete or restore there.

`expected_count` is a guard, not a lock. A delete or an update of one document is bound to the document that was counted. A delete or an update of many writes by the filter, so a row that starts to match between the count and the write is changed too. When that matters, add a field that no other writer changes (a version or a state) to the filter, or write one document at a time.

## What a change and a read refuse, and what they warn about

A bad request is a refusal with a hint, never an "internal error". These are refused before anything is sent to the database:

- **Types.** A filter must be an object, an update must be an object of operators (a pipeline-style update, a list, is not offered), a sort is an object or a list of `[field, 1 or -1]` pairs, a projection is an object.
- **A projection.** It may not include some fields and exclude others (only `_id` may be turned off next to included fields). A field may be a flag, `$slice`, `$elemMatch`, `$meta` or an expression. JavaScript is never allowed.
- **An update.** It must be a non-empty object of these operators: `$set`, `$unset`, `$inc`, `$mul`, `$min`, `$max`, `$rename`, `$currentDate`, `$setOnInsert`, `$push`, `$pull`, `$pullAll`, `$addToSet`, `$pop`, `$bit`; each with an object as its body. Any other operator, and JavaScript, are refused.
- **Warnings.** A field in a projection or an update that the schema does not know is a warning in the answer (`warnings`), with a `did you mean` when a name is close (looked for in the first 20 unknown names only). At most 100 unknown names are listed; the rest are one last line, `... and N more unknown fields`. It does not stop the call.

A string `_id` in a `$match` is turned into the id type of the collection at every depth: in `$facet`, and in the `pipeline` of a `$lookup` or `$unionWith` (with the id type of the collection that one reads). Documents you insert or update are data and are never guessed.

A single update changes exactly the document it names: the id is found first and the update is narrowed to it, so the journal and the change cannot disagree. A page cut because one document is larger than the response limit says so in its notes; project the fields you need.

The journal has the same keys for every read (`filter`, `with_deleted`, and for a find the names of the projected fields, `sort`, `limit` and `skip`). An insert records the names of the fields it wrote, never their values.

## How a change is written

A change goes through the model of the collection, as the same call does in your application. A collection without a model is not visible, so the `change` tool refuses it with the hint to add its model to `--models`.

A change names a `way` and a `step` of that way. The tool description, the instructions of the server and `describe` with the topic `writes` are built from one table, so they always list the same ways and steps.

| way | step | what it calls | revision | cache | hooks | check of the model |
|---|---|---|---|---|---|---|
| `query` | `update` | `Model.find(filter).update(operators)` | renewed | reset | do not run | none |
| `query` | `delete` | `Model.find(filter).delete()` (`hard` removes) | renewed (a soft delete) | reset | do not run | none |
| `query` | `restore` | `Model.find(filter, with_deleted=True).restore()` | renewed | reset | do not run | none |
| `object` | `insert` | the model is built, then `insert_many` of the model | the first revision (a document that carries the revision key is refused, on every model) | reset | run only if `run_hooks` is on | the types are checked (a refused document names the field and pydantic's message, never the refused input) |
| `object` | `change` | each document is loaded, the fields in `set` are assigned, and only the changed fields are written atomically under the caller's filter guard (never upserting) | checked, renewed | reset | run if `run_hooks` is on, skipped if it is off (`SaveChanges` with state management, `Save` without it) | as the model sets it (`validate_on_save`, `validate_assignment`) |
| `object` | `delete` | each loaded document `.delete()` (`hard` removes) | checked, renewed | reset | run if `run_hooks` is on, skipped if it is off | as the model sets it |
| `object` | `restore` | each loaded document `.restore()` | checked, renewed | reset | run if `run_hooks` is on, skipped if it is off | as the model sets it |

The two ways share every guard: the rights, the cap `max_affected`, `expected_count`, `many`, `dry_run` (a plan loads nothing and runs no hook), the journal entry (it names the way) and the audit. The answer says which way ran (`way`) and what did not run in its notes. A write by object with `expected_count` that writes fewer documents than that number (the others changed after they were read, already hold the values, or the model does not save the field) answers `ok: false` with a hint, the same as the admin panel, which then shows what is stored now.

The `query` way is fast and bulk: it writes by filter and operators without running hooks or model validation. The `object` way is slower and safer: it processes documents one by one, runs model hooks when enabled, and rejects concurrent edits with `RevisionChangedError`.

Error behavior on `object` writes:

- **Hook failure:** stops the write and returns `HookError` with only the error kind and a hint (the hook's message stays in the server log as `__cause__` so secrets are not leaked). The journal records how many documents were written before stopping.
- **Invalid stored value:** a model without `validate_on_save` can store a value its own field rejects; the row is written, counted in the journal, and the call returns `StoredValueError` advising to write by `query` or fix the value.

Hooks are code of your application, so they are off by default. The hooks of a collection run in a write by object only when its `run_hooks` is on, in the config file:

```toml
[collections.orders]
run_hooks = true
```

With `run_hooks` off (the default), `object` still works: each step loads or builds the model, validates and converts field values (even without `validate_assignment`: `"7"` for `n: int` becomes `7`, and `"abc"` is refused), and checks the revision, while skipping hooks and noting that in the response. `way` controls how the model is used; `run_hooks` controls only whether hooks run.

- **Shared with Admin:** the admin panel uses the same code and rules - single-document edits run by `object` (skipping hooks when `run_hooks` is off), and bulk edits run by `query` unless hooks must run (see [Admin panel: your models](admin-models.md), "Hooks and the panel"). `describe` (`models` topic) reports `run_hooks`, `state_management`, and `validates` per model.
- **Atomic `change` step:** whether or not `use_state_management` is enabled, `change` writes only the modified fields atomically under the caller's filter guard and never upserts. Concurrent edits to unrelated fields and untouched stored keys are preserved; if the document was deleted or its guarded fields changed after read, `RevisionChangedError` is raised. Hooks still follow state management (`SaveChanges` when on, `Save` when off).
- **Rules for `set`:** `$unset` is refused on `object` (`"a field cannot be removed here; clear its value instead"`, with a hint to use `query`). Values in `set` are plain JSON field values, not operators. Undeclared fields, `_id`, and the revision field are refused; on models that allow extra fields, method/property names and keys starting with `_` or `$` or containing `.` are also refused.

```json
{"way": "query", "step": "update", "collection": "orders", "filter": {"status": "draft"}, "update": {"$set": {"status": "done"}}, "many": true, "expected_count": 12}
{"way": "object", "step": "change", "collection": "orders", "filter": {"_id": "..."}, "set": {"status": "archived"}, "expected_count": 1}
{"way": "object", "step": "insert", "collection": "orders", "documents": [{"status": "draft"}]}
```

A write by query does not check the value against the types of your model, so a write with a wrong type is stored as it is, and a later read of the collection by the model can fail:

```json
{"way": "query", "step": "update", "collection": "plain_n", "filter": {"n": 1}, "update": {"$set": {"n": "abc"}}, "expected_count": 1}
```

With `n: int` in the model this call stores the text `"abc"`. To get the check of the model, write by object on a model that validates. To stay safe: look first with `dry_run`, name the count you expect with `expected_count`, keep `max_affected` low (`McpConfig(max_affected=...)`, `max_affected` in `[policy]` or `--max-affected`), give the token a narrow right, and keep the checks of your application where the application writes.

Every insert is validated against the model before writing:

- **Declared fields & types:** undeclared keys are refused and named (`"undeclared fields: x"`) unless the model allows extra fields. Values are stored as the model holds them (e.g., extended-JSON `{"$numberLong": "5"}` for an `int` field is stored as `5`). Any document carrying the revision key (`_revision_id` or custom) is refused because Beanie manages revisions.
- **Class families (`Settings.is_root`):** documents are validated and saved through the class named by the class key (`_class_id` or custom `class_key`). For example, `{"_class_id": "Animal.Dog", "barks": true}` is saved as `Dog` (sibling fields are refused; omitting the class key saves as the root; unknown class IDs are refused with a hint listing valid IDs).
- **Updating, deleting & describing families:** `change` and `delete` reach all classes in the family, preserve each document's class (the class key itself cannot be changed), and validate changes against each document's class. `describe` (`models` topic) reports `class_key`, `class_id`, immediate `parent`, and all descendant `children` (`class_id` -> model name). Pass the root (or any child) to `open_session(..., models=...)`.

```json insert-child
{"way": "object", "step": "insert", "collection": "animals", "documents": [{"_class_id": "Animal.Dog", "name": "rex", "barks": true}]}
```

An insert of a row that is born marked as deleted (the delete mark is set in the document) needs the right Delete as well as Add, and `restore` needs the right Delete.
