# Admin panel: the notebook

A notebook of Python cells, written with the real Beanie, on a page of the [admin panel](admin.md). There is one notebook, with direct access to the database. Before you give it to anybody, read [what the right gives](admin-notebook-security.md#what-this-right-gives): in the container kind a fence limits a cell to what the role may read, but it is a fence, not a border, and the local kind reads past every limit of the role.

## Using it

Each notebook runs in its own Python process with top-level `await`, shared cell variables, your registered `Document` models, and `beanie.charts`:

```python title="Notebook cell"
from beanie import agg

rows = await (
    Order.find(Order.status == "paid")
    .frame()
    .group_by(Order.region)
    .agg(revenue=agg.Sum(Order.total))
    .sort("-revenue")
    .to_list()
)
chart.bar(rows, x="region", y="revenue", title="Paid revenue by region")
```

![Beanie Admin notebook view with executed chart output (light theme)](../assets/screenshots/admin-notebook-light.png#only-light)
![Beanie Admin notebook view with executed chart output (dark theme)](../assets/screenshots/admin-notebook-dark.png#only-dark)

- Each notebook has its own Python process. Cells share variables, support top-level `await`, and show the value of the last line.
- Ready in every cell: `client` (the pymongo client of your session, it connects at the first use) and `chart` (`chart.bar`, `chart.barh`, `chart.line`, `chart.area`, `chart.scatter`, `chart.histogram`, `chart.heatmap`; `chart.hist` is an alias for `chart.histogram`). Beanie itself is installed: `import beanie` and `from beanie import agg` work. Cells read data through your registered Beanie `Document` models (`Model.find(...)`, `Model.find(...).raw()`, `Model.aggregate(...)`, and `Model.beanie_model.database()`), not a `db` global. In the local kind your own models and `agg` are also ready in every cell, because the child process imports your application.
- Documents, lists of documents and Frame results show as tables. All 7 `chart` functions (`bar`, `barh`, `line`, `area`, `scatter`, `histogram`, `heatmap`) validate and draw through the single chart engine `beanie.charts`, forwarding its options (`color`, `accent`, `stack`, `title`, `subtitle`, `reference`, `width`, `height`). A cell sends plain chart data, never markup, and the panel draws it with `beanie.charts`. The engine rules apply to what is drawn: a missing value (`null` in an imported file or `NaN`) is a gap, a number above 1e15 or a nonzero number below 1e-6 is not drawn (scale the data first), and a chart shows at most 200 bars or 2000 points. A chart that the engine refuses is not drawn: the cell shows "The chart cannot be drawn:" with the reason and the hint of the engine in its place, and the other outputs of the cell stay. The panel serves `beanie-charts.css` and `beanie-charts.js` itself, so the page policy stays `'self'`.
- Sensitive fields are masked when a document is printed, logged or shown, and `.reveal()` on the field value shows one (`doc.email.reveal()`). `Frame` table exports (`to_pandas()`, `to_polars()`, `to_arrow()`) unwrap `Sensitive[T]` values via `.reveal()`. This protects you from accidents (a value pasted into an exported notebook), it is not a permission: see [the limits of the hiding](admin-notebook-security.md#what-this-right-gives) and [Where Beanie hides sensitive data and where it does not](../odm/sensitive.md#where-beanie-hides-sensitive-data-and-where-it-does-not).
- Stop asks the running cell to stop, and ends the process if the cell does not answer. Restart ends the process and clears the variables. A cell that runs longer than `AdminConfig.notebook_timeout` (600 seconds) is ended.
- Export gives a `.ipynb` file. What a cell showed never holds the login (best effort).
- Every run is written to the edit log before the code starts: who, when and a hash of the code. If the log cannot be written, the cell does not run.
- Default limits: 5 notebooks per person, 60 cells per notebook, 100,000 characters per cell, and idle shutdown after 30 minutes without use. Cell output is cut at 64,000 characters for streams (`print`), 20,000 for text values, 80 characters per table cell (1,000 full text), 2,000 raw items / 4 MB per cell, and 1 MB per message with `"more output was cut"`. See [Notebook limits reference](#notebook-limits-reference) to tune every limit.

## Where notebooks are kept

A notebook belongs to the person who made it and stays until that person deletes it. Signing out, the end of the session and a restart of the panel do not touch it. What is temporary is the process of the notebook (its variables): it ends when you sign out and after 30 minutes without use. In local mode a restart of the panel also ends the child process; in container mode containers are not reset by a panel restart and instead end on graceful shutdown or when no panel pod renews their 30-second lease. The process starts again with the next cell.

- **Local run mode:** one `.ipynb` file for each notebook in a folder, by default `~/.beanie/notebooks/<name>/` (set `notebook_folder` in `[admin]` or in `AdminConfig`). The files are valid notebooks: Jupyter and VS Code open them, and you can keep them in git. The file has no setup cell (see `setup()` below): use Export to get one that runs outside the panel.
- **Server and embedded modes:** one card for each notebook in the collection `<service_collection>_notebooks` of the service database (`_beanie_admin_notebooks` by default). The card holds the compressed `.ipynb` file. The collection is closed to the assistant, to MCP and to the cells of a notebook, so nobody reads the code of another person through them. A card belongs to the **id** of the person, not to the name, so renaming a person does not lose their notebooks (the same id is the key of their saved queries, typed keys, chats and edit-log entries). A card that an earlier build of the v3 panel stored under the name of the person is not found any more: export the notebook from that build, or set the `owner` of the card to the id of the person (`await Accounts(db).get_user(name)` gives `.id`) in `<service_collection>_notebooks`, and it opens again.

The compressed file of one notebook is at most 8 MB (`max_file_compressed`), and unpacked at most `max_upload`. A save over a limit is refused with the limit named, and what is stored stays as it was. If you open the same notebook in two places and save in both, the second save says that the notebook was changed in another browser and does not overwrite the first; reload the page to read the other change.

### What is stored of a result

The code and the text of a cell are always stored. The result of a cell (its output and its error) is stored with the notebook, except in these cases, and then the cell says why under its output:

- **The cell read a collection that holds sensitive data, or that no model describes.** A result can hold what the cell read, so it is shown but not stored. The collections a cell read are known in the container notebook, where the guard records them.
- **An earlier cell of the same kernel read it.** A variable carries what it read to a later cell, so a cell is judged by every collection the kernel has read since it started, until you restart it. A cell whose run ended in a timeout, a crash or a stop did not report its reads, and counts as unknown (and so do the cells after a stop that left the kernel alive).
- **The notebook cannot tell what a cell read.** This is the local notebook (a plain child process). Every collection is unknown there, so its results are not stored.
- **The notebook is set not to store results.** The box "Save the results of the cells" on the notebook page turns it off for that notebook (the same as "omit output" in other notebooks).
- **The result does not fit.** If storing a new result would take the file over `max_file_compressed`, that result is not stored and the cell says so; the results already stored and all the code stay.

The guard fences the registered models the cell gets. A cell that opens its own connection (`client`, `Model.beanie_model.database()`) is not fenced, so what it reads is not recorded.

The sensitive and unknown cases change with the admin setting `store_sensitive_outputs` (`[admin]` in the config file, or the field of `AdminConfig`; off by default). With it on, results are stored whatever the cell read, so the file can hold personal data: keep the folder or the service database as private as the data itself, and keep notebook files out of git (or strip the results, for example with `nbstripout`). The admin setting `output_retention_days` (off by default) removes the stored result of a cell once it is older than that many days, by rewriting the file when the notebook is next read; the cell says "result removed: it was older than N days". The code stays. Running the cell again starts a new age; saving the notebook without running it does not. When you open a notebook, a stored result of a cell that read a collection your role can no longer read is hidden with a sentence ("run the cell again"); the store keeps it, and a role that gets the right back sees it again. A result that was stored before the rule applied to it is removed from the store at the next save of the notebook.

## `setup()`: the same cell in the panel and outside it

A notebook that you export and run in your own Jupyter, a script or a console needs the same names as a cell in the panel. One call gives them:

```python
from beanie.notebook import setup

session = await setup()
db = session.db
```

`setup()` returns a `NotebookSession` with `client`, `db`, `chart` and `models` (`db` is for low-level access when needed). Inside the panel, cells are ODM-first and expose `client`, `chart`, and your registered models (never a `db` global). The exported file of the panel starts with a cell that calls `setup()`.

- **In the panel** the process of the notebook has made them already, and `setup()` returns those. The connection cannot be changed: `setup(uri=...)` is an error.
- **In a container notebook the cell reads with the rights of your role** (a fence, not a security border: [what it does and does not stop](admin-notebook-security.md#the-rights-fence-of-the-container-kind)). The registered models show only the collections your role may read, a pipeline needs the aggregate right and the right to read every collection it joins, and a refusal names the collection and lists the allowed ones. A change of your role takes effect at the next start of the notebook.
- **In a container notebook** the kernel has made the client and the database from the login after it started, and `setup()` returns those (the same `client`, `chart`, models and database handle). The login is not in the environment, and `setup(uri=...)` is an error there too. It needs an image that has Beanie.
- **Outside the panel** the address comes from the environment variable `BEANIE_NOTEBOOK_URI` (for example `mongodb://localhost:27017/mydb`), or from `setup(uri=...)` on the first call. The modules with your models are named in `BEANIE_NOTEBOOK_MODELS`, separated by commas, and are ready to use after the call. If the address is missing, the error says which variable to set. The database is the one in that address: the notebook does not read `BEANIE_DB`, so put the name in the address (`mongodb://localhost:27017/mydb`).
- **A second call** gives the same session, also from another thread or event loop; the first call makes it, and calls that come together wait for it. The address cannot change after that: restart the process to use another one.
- **If the connection fails** the error says why, the client is closed, and the next call may try again.
- **`chart` outside the panel** is not a drawing tool: `chart.bar`, `chart.barh`, `chart.line`, `chart.area`, `chart.scatter`, `chart.histogram`, and `chart.heatmap` raise `NotebookError` with a hint to use your own plotting library, because charts are drawn by the admin notebook.
- **One `ChartError`** inside the panel across both local and container notebooks: invalid chart calls raise `beanie.exceptions.ChartError` with a hint.

## Who can open it

Only a person who holds the right **Notebook with direct database access** (`Right.NOTEBOOK`, `$tools:notebook-direct`). It is a tick on a role, in no preset but `analyst`. The built-in administrator, who holds every right, holds it too. Without the right there is no notebook page and no link; the ordinary Frame of the queries stays for everybody.

In **server and embedded modes**, real database-level access limits for notebooks are enforced on the MongoDB side through each role's dedicated read-only `notebook_login` — notebooks never reuse the panel's own MongoDB connection. Generate the least-privilege MongoDB user plan for a role with:

```shell
beanie notebook login-plan --role <name>
```

The first holder is made by the operator on the command line, because in the panel only a holder can give the right:

```shell
beanie admin --connection-string "$MONGODB_URI" role create analysts --mode full --right '$tools:notebook-direct' --notebook-login analysts
```

The command prints what the right gives and writes the grant to the edit log. Saving the role again with `role create --replace` and without `--right $tools:notebook-direct` silently takes the right away (the `revoke` entry stays in the log).

## Two kinds

- **container** (the one for a shared panel): each notebook runs in its own container with no network. It reaches the database only through one socket, with a login that the operator made. You set it up in [set up the container notebook](admin-notebook-container.md).
- **local** (the panel started on your own machine, `RunMode.LOCAL`): a child process as the user of the panel. **It is not a sandbox**: a cell can read your files, start programs and use the network, and your application hooks are live. It runs directly against the panel's local MongoDB connection (`--connection-string`) without requiring a separate read-only login. You may optionally give it a dedicated read-only login in `notebook_uri` (when set, it is verified to be read-only and is placed in the child process environment, so the same user can see it in `/proc/<pid>/environ`). The runner of the container kind can read it from a file instead. In the server and embedded modes it does not start (a start error that says to use `container`).

=== "Container (shared panel)"

    ```toml title="beanie.toml"
    [admin]
    notebook = "container"
    notebook_runner = "http://127.0.0.1:8400"
    notebook_gateway = "127.0.0.1:8401"
    ```

=== "Local (developer machine)"

    ```toml title="beanie.toml"
    [admin]
    notebook = "local"  # default in local run mode; refused in server/embedded modes
    ```

The default is `local` in the local run mode, and `off` everywhere else. If the panel has no connection string and no `notebook_uri`, the notebook stays off and the page says why.

The details, what the login can and cannot protect, and the advice for the operator are on [the notebook with direct database access](admin-notebook-security.md).

## Notebook limits reference

The operator can change these numbers in the section `[admin.notebook_limits]` of the config file, or with `AdminConfig.notebook_limits` on your own site (see [Configuration file & flags](admin-config.md#notebook-limits)). Each number is a whole number from 1 up to a highest value:

| Key | Default | Highest | What it limits |
|---|---|---|---|
| `max_notebooks` | 5 | 50 | open notebooks of one person |
| `max_cells` | 60 | 500 | cells of one notebook |
| `max_code` | 100000 | 1000000 | characters of the code of one cell |
| `max_notebook_title` | 60 | 200 | characters of a notebook title |
| `max_text` | 20000 | 200000 | characters of one text output |
| `max_stream` | 64000 | 1000000 | characters of what one cell prints |
| `max_stream_slack` | 100 | 1000 | room for the note at the end of a cut stream |
| `max_rows` | 200 | 2000 | rows of a table |
| `max_columns` | 40 | 200 | columns of a table |
| `max_cell_text` | 80 | 500 | characters of a value in a table cell |
| `max_cell_value` | 1000 | 10000 | characters of the whole value of a table cell |
| `max_column_name` | 200 | 1000 | characters of a column name |
| `max_source_name` | 100 | 1000 | characters of the name of the source of a table |
| `max_error_name` | 100 | 500 | characters of an error name |
| `max_error_message` | 500 | 5000 | characters of an error message |
| `max_failed_message` | 1000 | 10000 | characters of the reason a notebook could not start |
| `max_reason` | 100 | 1000 | characters of the reason a container stopped |
| `max_upload` | 67108864 | 268435456 | bytes of a notebook file that the import reads (64 MB; the body of the import is this and 1 MB more) |
| `max_file_compressed` | 8388608 | 67108864 | bytes of an imported file after compression (8 MB) |
| `max_cell_output` | 1048576 | 10000000 | characters of the text outputs of one cell of an imported file |
| `max_import_title` | 120 | 500 | characters of the title of an imported notebook |
| `notebook_import_parallel` | 4 | 8 | imports of a notebook file that run at once; the others are told "import busy" |

The panel obeys all of them when it keeps and shows what a cell made. The numbers of `max_text`, `max_stream`, `max_rows`, `max_columns`, `max_cell_text` and `max_error_message` reach the process that runs a cell, so a raised value works and a lower one is obeyed there too, not only in the panel. In the container kind the kernel `ready` handshake carries `beanie.__version__`, and the runner requires the image to match the panel's Beanie version.
