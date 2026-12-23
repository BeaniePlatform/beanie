# Admin panel: documents, queries and analysis

Browse collections, edit fields and nested values in place, run `Find`, `Aggregate`, and transactional `Update` queries with Visual Explain, and build `Frame` analyses with all 7 `beanie.charts` chart types. Part of the [admin panel](admin.md).

## Browsing documents: List, JSON, and Table

Every collection opens in one of three views — **List**, **JSON**, or **Table** — with the active view stored in the URL (`view=`) so links preserve it.

![Beanie Admin overview and collections list (light theme)](../assets/screenshots/admin-overview-light.png#only-light)
![Beanie Admin overview and collections list (dark theme)](../assets/screenshots/admin-overview-dark.png#only-dark)

- **List view (default):** Each document is a card of `key: value` lines. Objects and arrays expand in place with guide lines, showing their size when collapsed (`{} 4 fields`, `[] 3 items`) and numbered array items. Use **Expand all**, **Collapse all**, and the **Sort** box to navigate quickly.
- **JSON view:** Collapsible MongoDB Extended JSON (`ObjectId("...")`, `ISODate("...")`, `NumberLong(...)`).
- **Table view:** One row per document and one column per field, with sortable column headers and pinned row actions (**Open**, **Duplicate**, **Delete**). By default the table expands one level of nested objects (`address.city`) up to 8 columns (or `ModelAdmin.list_display`). Use **Columns** (`cols=`) to pick schema paths, including array-of-object paths (`departments.employees.name`). Clicking a nested cell badge (`[3]`) drills into that sub-value as its own table with a breadcrumb trail (`companies / document / departments / 0 / employees`).

![Beanie Admin document detail and Duplicate/Create dialog (light theme)](../assets/screenshots/admin-document-drawer-light.png#only-light)
![Beanie Admin document detail and Duplicate/Create dialog (dark theme)](../assets/screenshots/admin-document-drawer-dark.png#only-dark)

### Links, IDs, and display limits

- **`Link[T]` and `_id` types:** Links to models with `ObjectId`, `UUID`, `int`, or `str` IDs display the target document and filter with `owner|is|<id>` using the target model's declared `_id` type. `_id` values always display as text regardless of type.
- **`UUID` and `Decimal`:** `UUID` fields display and filter in their 36-character form and edit in place. `Decimal` fields serialize as `{"$numberDecimal": "12.50"}` in JSON and edit as plain text.
- **Empty collections:** A registered model whose collection has no documents yet still appears in the sidebar and opens cleanly.
- **Safety limits:** All values are HTML-escaped. Very large documents truncate cleanly at depth 8, 100 children per value, or 1,500 total values with a notice explaining what was omitted.

## Inline editing (including nested fields and list items)

Existing documents are edited directly in place — on the document page and across List, JSON, and Table views. Where your role allows writes, hovering any editable field reveals a pencil icon (double-clicking the value does the same).

![Beanie Admin inline editing with staged diff and save bar (light theme)](../assets/screenshots/admin-inline-edit-light.png#only-light)
![Beanie Admin inline editing with staged diff and save bar (dark theme)](../assets/screenshots/admin-inline-edit-dark.png#only-dark)

### Top-level, nested sub-element, and list-item editing

- **Scalar fields:** Click the pencil (or double-click) to open an inline editor. Press `Enter` to stage the edit or `Esc` to cancel. `Literal`, `Enum`, and low-cardinality string fields open as a choice list.
- **Nested sub-elements and list items:** Hover any nested field inside an embedded object or any element inside a list to edit that individual leaf directly with its own pencil icon, without editing the surrounding JSON.
- **Whole-object / array JSON:** Click the outer pencil on an object or array to edit the entire structure as formatted JSON (`Ctrl+Enter` to stage).
- **Staged diff review:** Staged changes highlight in yellow with the previous value struck through and an undo arrow. Nothing is written until you click **Save** on a document or **Save all** / **Cancel all** in the top bar. Navigation links stay disabled while unsaved changes are pending.

### Validation, null handling, and optimistic concurrency

- **Optimistic concurrency:** If another user modified a document since you loaded the page, saving that document stops with a side-by-side conflict banner offering **Overwrite with my value** or **Discard my change**. Other documents in the same **Save all** batch still save normally.
- **Model validation & permissions:** Every inline edit respects the panel mode, role permissions, `fields`/`exclude` rules (hidden fields, `_id`, deleted documents, and nested table columns have no pencil), and Pydantic model validation. Validation errors appear next to the field — never on a separate error page.
- **Missing optional fields & `fieldsets`:** Optional fields declared on the model but absent from the stored document appear on the document page as `not set` with a pencil. Models with `fieldsets` group fields under their headings (remaining fields under `Other`).
- **Explicit `Set to null` control:** Every nullable field (`X | None`) shows a **Set to null** checkbox next to the input. A blank string saves as `""` for text fields and is a no-op for other optional fields; ticking **Set to null** is the only way to store `null` (or remove the key when `keep_nulls = False`). Leaving both checkbox and input untouched preserves the stored state (`null`, `""`, or missing).
- **Large documents:** Inline editing, duplicate, and delete load the full document so long strings (`max_string_len`) are never truncated on save. Documents exceeding `max_response_bytes` (256,000 bytes by default) disable inline editing and display a hint to update them by query instead.
- **Audit trail:** Every save records the changed field names (never values) in the edit log. The document page only reads the edit log when the user's role holds the `History` right.

## By query or by object

Every write through the panel uses your model in one of two ways (see [Admin panel: your models](admin-models.md#hooks-and-the-panel)):

- **By object:** Single-document edits always validate through the model and check revisions. Model hooks run only when `ModelAdmin.run_hooks = True` and are skipped otherwise.
- **By query:** Bulk deletes run by query (no hooks, no model validation, revision advances) unless `run_hooks = True`. The MCP server follows the exact same rule.

The post-write banner and edit log always record which path ran and whether hooks executed.

## Soft delete

For models with `Settings.use_soft_delete = True`, the collection list adds a **Show deleted** toggle (off by default). When enabled, soft-deleted documents appear greyed out with a `deleted` badge and can be opened or restored (without the toggle, opening a deleted document returns 404).

- **Deleting a live document:** Opens a dialog with **Mark as deleted** (default — sets `_deleted_at`) and **Delete permanently** (removes from MongoDB after typing `delete`).
- **Deleted documents:** Cannot be edited in place or duplicated. Use **Restore** to clear `_deleted_at` and advance the revision, or **Delete** to permanently remove them.
- **Bulk delete (`Delete selected`):** Counts live vs. already-deleted selections; soft-deleting skips already-marked rows and asks you to type the count, while permanent delete requires typing `delete`.
- **Creating & duplicating:** New and duplicated documents run through the model: omit `_id` to let the model generate it (`ObjectId` or `default_factory`), or supply an explicit `_id` to keep it.

The edit log records soft deletes as `delete` and permanent deletes as `hard_delete`.

## Export

Use the **Export** menu on any collection to download rows matching the active filter, search, and sort (up to the policy `max_limit`, or only the ticked rows):

- **JSON (`json`):** Indented MongoDB Relaxed Extended JSON (`{"$oid": ...}`, `{"$date": ...}`).
- **CSV (`csv`):** Header row plus the active table columns (`list_display` or `cols=`). Strings starting with `=`, `+`, `-`, or `@` are prefixed with `'` to prevent spreadsheet formula injection.
- **Full strings & truncation:** Long strings are exported in full (`max_string_len` is display-only). Truncated exports include the `x-export-truncated: true` response header.
- **Permissions:** Requires read access on the collection and, for explicit-right roles, the `export` right.

## The Query page (`Find | Aggregate | Update`)

The Query page gives you an IDE-grade MongoDB workspace with three modes — **Find**, **Aggregate**, and write-gated **Update** — plus field/operator autocomplete, **Visual Explain**, and **List | JSON | Table** results (defaulting to **List**).

=== "Find"

    ```json title="Filter, sort, skip, and limit"
    {
      "filter": {"status": "paid", "total": {"$gte": 100}},
      "sort": {"placed_at": -1},
      "limit": 20
    }
    ```

=== "Aggregate"

    ```json title="Pure MQL aggregation pipeline"
    [
      {"$match": {"status": "paid"}},
      {"$group": {"_id": "$region", "revenue": {"$sum": "$total"}}},
      {"$sort": {"revenue": -1}}
    ]
    ```

=== "Update (write-gated)"

    ```json title="Filter + update with Preview & transactional validation"
    {
      "filter": {"status": "pending"},
      "update": {"$set": {"status": "reviewed"}}
    }
    ```

- **Find mode:** Run MongoDB filter queries with optional sort, skip, and limit, with autocomplete for model fields and MQL operators.
- **Aggregate mode:** Run pure MQL aggregation pipelines with Extended JSON (`{"$date": "2024-01-31T00:00:00Z"}`, `{"$oid": "..."}`). JavaScript stages (`$where`, `$function`, `$accumulator`) and writing stages (`$out`, `$merge`) are always refused.
- **Update mode (write-gated):** Available only to roles with write permission on the collection. Click **Preview** to inspect matched documents before applying. On execution, updates validate affected documents through your Pydantic model inside a MongoDB transaction — if any document fails validation, the entire update **automatically rolls back** and reports the exact validation error.

![Beanie Admin Query page Update mode with transactional validation rollback (light theme)](../assets/screenshots/admin-query-update-rollback-light.png#only-light)
![Beanie Admin Query page Update mode with transactional validation rollback (dark theme)](../assets/screenshots/admin-query-update-rollback-dark.png#only-dark)

- **Visual Explain (`executionStats`):** Click **Explain** to inspect the MongoDB execution plan visually — stage tree, index scan vs. collection scan badges, keys examined, documents examined, and execution time — alongside side-panel value distribution for filtered and summed fields.

![Beanie Admin Query page Visual Explain executionStats plan tree (light theme)](../assets/screenshots/admin-visual-explain-light.png#only-light)
![Beanie Admin Query page Visual Explain executionStats plan tree (dark theme)](../assets/screenshots/admin-visual-explain-dark.png#only-dark)

- **Security & audit:** Every query runs through the shared data service, enforcing role collections, policy limits, and audit logging. Audit events record operation shape and error codes — never document values or raw driver duplicate-key text.

## Code instead of a pipeline

The assistant and the MCP server also accept Beanie or `Frame` expressions:

```python
frame("orders").filter(col("amount") > 10).group_by("plan").agg(
    revenue=Sum("amount")
).sort("-revenue")
```

The code is never executed as arbitrary Python. Beanie parses the AST and allows only `Frame` steps (`filter`, `select`, `with_columns`, `group_by`, `sort`, `limit`, `join`, `time_bucket`, ...), `col("path")`, accumulators (`Sum`, `Avg`, `Count`, ...), `beanie.agg` expressions (`Upper`, `Year`, `Round`, `Coalesce`, ...), and literals/comparisons. When models are registered, `Order.find(Order.status == "paid").frame()` works too. Imports, leading-underscore names, loops, comprehensions, f-strings, and `raw_stage` are refused with the location and allowed forms. The parsed expression compiles through the real `Frame` builder and passes through the same data-service gate.

## Saved queries

Save any query under a name on the Query page (or via the assistant and MCP server) and re-run it later:

- **Local mode:** Stored in panel memory for the current process.
- **Server and embedded modes:** Stored in `<service_collection>_saved_queries` (`_beanie_admin_saved_queries` by default) and shared across all panel and MCP server instances within seconds.
- **Ownership & access:** Saved queries belong to their creator's user ID (`owner` + `name` is unique): saving a name again replaces your own query, unless that query reads or writes a collection you may not open: then the save is refused with "the name 'x' cannot be used" and the query stays. Users see only their own queries; administrators see all queries and can address duplicates as `owner/name`. The panel hides a query that reads or writes (a join, `$out`, `$merge`) a collection you may not open from the list, the side list, `?use=` and delete, and a query that writes is never saved there. Running a saved query always enforces the runner's own role policy. When a user is deleted, their queries remain visible to administrators as `(deleted user <name>)` for cleanup or copying.

## Analysis

Every model has an **Analysis** tab for visual, no-code `Frame` exploration with all 7 `beanie.charts` chart types. Add, reorder, or edit steps (`filter`, `join`, `group`, `sort`, `limit`) with the collapsible **Fields** drawer showing your model schema, then switch between **Table** and any chart type:

- **Bar** (`bar`) and **Horizontal bar** (`barh`)
- **Line** (`line`) and **Area** (`area`)
- **Scatter** (`scatter`)
- **Histogram** (`histogram`)
- **Heatmap** (`heatmap`)

![Beanie Admin Analysis tab with Frame steps and beanie.charts visualization (light theme)](../assets/screenshots/charts-analytics-light.png#only-light)
![Beanie Admin Analysis tab with Frame steps and beanie.charts visualization (dark theme)](../assets/screenshots/charts-analytics-dark.png#only-dark)

Every analysis shows the generated Python `Frame` code and MongoDB pipeline side by side:

- **Shareable URLs:** Steps live in the query string, validated against your model schemas and role permissions on every load.
- **Open in notebook:** Jump straight from an analysis into a Python notebook cell pre-populated with the exact `Frame` query and chart call.
- **Save analysis:** Save the pipeline under a name (letters, digits, dots, dashes, underscores) and open it directly on the Query page.
- **Limits & execution footer:** The `limit` step accepts 1 to `analysis_max_rows` (default `1000` in `[admin]`) as a pipeline stage before subsequent steps, while table output stays bounded by `max_limit` (default `200`). The footer reports exactness, documents scanned, index usage (or collection scan), and elapsed time.
- **Joins:** Only collections your role may open can be joined; each join aliases to the lower-case model name and refuses duplicate join aliases clearly.
