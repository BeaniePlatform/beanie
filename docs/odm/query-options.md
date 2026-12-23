# Options of a query

A query carries options: the database it runs in, a session, driver options such as `collation`, `hint` and `max_time_ms`, and the shape of the answer (`sort`, `skip`, `limit`, `projection_model`, `ignore_cache`, `nesting_depth`). An option that a call cannot use is never dropped silently. This page says, for every way to run a query, what happens to every option. It is checked by a test that runs every pair on a real server.

The ways to run a query are called executors here: `to_list`, `first_or_none`, `count`, `exists`, `distinct`, `update`, `upsert`, `replace_one`, `delete`, `aggregate`, `frame`, `paginate` and the same calls of `find_one`. A name like `find_one.count` means `find_one(...).count()`. A query that follows links (`fetch_links=True`) has the same rules, and the exceptions are written in the tables.

## Three kinds of options

| Kind | Options | What happens |
|---|---|---|
| The driver takes it | `collation`, `hint`, `session`, the database, `max_time_ms` (reads) | The option goes into the one command that the driver sends. A `max_time_ms` of a query goes out as `maxTimeMS` in `find`, `aggregate`, `count` and `distinct`. |
| Two steps | `sort`, `skip`, `limit` of an `update` or a `delete` | The driver has no such option for a write, so the write runs in two steps: the ids are read with the option, then the write goes by those ids. The two steps are not atomic, see [atomic and non-atomic operations](atomicity.md). |
| No sense | `projection_model`, `ignore_cache`, `max_time_ms` and `nesting_depth` of a write, `ignore_cache`, `fetch_links`, `nesting_depth` and `nesting_depths_per_field` as arguments of `distinct()` (set them on the query instead), a search stage on a write, a `filter` of `distinct` that is not a mapping | A `QueryError` with a hint, before anything is sent to the server. |

## Driver arguments have free names

A `find`, `find_one`, `count`, `distinct`, a write and `insert_many` take any other keyword argument and hand it to the driver as it is: Beanie keeps no list of the names, so an option that a new version of the driver takes works at once. (The `aggregate()` and `frame()` of a query take from it only the options in the table above, `collation`, `hint` and `max_time_ms`.) The names are part of the cache key of a read. When the driver or the server does not take a name, the call raises a `QueryError` that names the argument and has a hint, and the error of the driver stays in `__cause__`:

```python
await Product.find(Product.price > 3, foo=1).to_list()
# QueryError: the driver does not take the argument 'foo' of find(): ...
```

A write that is queued on a `BulkWriter` goes to the driver when the writer sends the queue, so a name or a value that the driver refuses (`collation=5`) comes out of the commit (the end of `async with BulkWriter()`, or `commit()`) as the same `QueryError`, with the same hint and the driver error in `__cause__`; the rows of that write are not written.

Among the names, a few are refused by Beanie itself, before the driver is reached, with a hint, because they have a place of their own: `lazy_parse` on a read (`find`, `find_many`, `find_all`, `find_one`, `get`, and the steps of a chain), `limit` and `on_error` on `find_one()`, `skip_sync` on `Document.update()`, `on_conflict` on a write (a query or a document), `return_document` and `response_type` on an update of many.

## What a query gives to `aggregate()` and `frame()`

`aggregate()` and `frame()` of a query take its database, its session, `collation`, `hint`, `max_time_ms` and `ignore_cache`. `frame()` also takes the search stage of the query. Which value wins when the query and the call both name an option:

- For `collation`, `hint` and `max_time_ms` the argument of the call wins.
- `ignore_cache` follows the same rule: a `False` in the call switches off the `True` of the query, and a call that names none keeps the one of the query.
- The projection model of the query is the result model of the call when the call names none. A `projection_model` in the call wins.

## Options a write refuses

An `update`, an `upsert`, a `replace_one`, or a `delete` of a query (also of `find_one`) refuses these options of the query, with a `QueryError` that names the option and has a hint:

| Option | Why it has no sense for a write |
|---|---|
| `projection_model` | A write changes whole documents and reads no fields. |
| `ignore_cache` | A write does not read the query cache. |
| `max_time_ms` | The driver has no time limit for an update or a delete. Await the write inside `with pymongo.timeout(seconds):` to limit its time. A write that runs in two steps (it has a `sort`, `skip` or `limit`, or a criterion on a linked field) is not refused: the first step, the read of the ids, takes the option. |
| `nesting_depth`, `nesting_depths_per_field` | A write does not load linked documents. A write that runs in two steps is not refused: the first step takes the option. |
| `batch_size` | A write opens no cursor, so `batch_size` and the other options of a cursor (`allow_disk_use`, `no_cursor_timeout`, `allow_partial_results`, `cursor_type`, `oplog_replay`, `show_record_id`) have no sense. A write that runs in two steps is not refused: the first step reads the ids with a cursor and takes the option. |
| `return_key` | A write needs the ids of the rows, and a read with `return_key` gives the keys of an index. It is refused also by a write that runs in two steps. |
| `raw` | A write changes whole documents and reads no raw dicts. |
| `on_error` | A write changes documents and does not parse rows. |
| a search stage (`search()`, `vector_search()`, `rank_fusion()`) | The write is built from the filter alone and would reach documents the search did not return. Read the ids first, then write by id. |

`ignore_cache` is refused with the same text when it is an argument of the write call (`Product.update_all(..., ignore_cache=True)`), even with the value `False`, unlike `find(ignore_cache=False)`, which is accepted, and `distinct()` refuses it with `distinct() does not take ignore_cache: distinct never uses the query cache.` (the value of the query, `find(ignore_cache=True).distinct(...)`, is accepted, see the table below).

```python
query = Product.find(Product.price > 3, ignore_cache=True)
query.update(Set({Product.price: 4}))
# QueryError: update() does not take ignore_cache from the query: a write
# does not read the query cache.
```

`paginate()` at the end of a query is a later `skip` and `limit`, and the last call wins, as in `skip().limit().skip()`: in every mode (`skip=`, `cursor=`, `after=`) the window of the page replaces the `skip` and the `limit` that the query had, `total` counts every row the query matches, and nothing is refused. `distinct()` of a model refuses a `filter` that is not a mapping or a Beanie expression (for example a list or a string) before the server is asked: `distinct filter must be a mapping or a Beanie expression, got list`.

A `hint` in `distinct()` is passed to the server as it is. MongoDB 8 accepts it. MongoDB 7 does not take it: `distinct()` raises `QueryError` "the database does not take the argument 'hint' of distinct() (server code 40415)", and the hint of the error ("Check the name 'hint' in the documentation of MongoDB for distinct(), or remove it.") is the one for any name the server does not take: the name is right, the server is too old.

## Options that the answer does not depend on

For these pairs the option cannot change the answer, so the call accepts it and does nothing with it. Each pair is tested on a real server: the call is accepted, and the answer is the one without the option. A pair that is not in this table is either used or refused. The table has 30 pairs; the same pairs on a query that follows links give 25 more, so 55 pairs are tested.

| Executor | Option | Why nothing changes |
|---|---|---|
| `count` | `projection` | A count has no documents to shape. |
| `count` | `ignore_cache` | A count does not use the query cache. |
| `count` | `sort` | The number of documents does not depend on their order. |
| `exists` | `projection` | An existence check has no documents to shape. |
| `exists` | `ignore_cache` | An existence check does not use the query cache. |
| `exists` | `sort` | Whether a document exists does not depend on the order. |
| `exists` | `limit` | A limit never changes whether a row exists. |
| `first_or_none` | `limit` | The call reads one document, so a limit does not change it. |
| `find_one.count` | `projection` | A count has no documents to shape. |
| `find_one.count` | `ignore_cache` | A count does not use the query cache. |
| `find_one.count` | `sort` | The number of documents does not depend on their order. |
| `find_one.exists` | `projection` | An existence check has no documents to shape. |
| `find_one.exists` | `ignore_cache` | An existence check does not use the query cache. |
| `find_one.exists` | `limit` | A limit never changes whether a row exists. |
| `count` | `batch_size` | A count opens no cursor. The same holds for `allow_disk_use`, `no_cursor_timeout`, `allow_partial_results`, `cursor_type`, `oplog_replay`, `show_record_id` and `return_key`: they are dropped where there is no cursor. |
| `find_one.count` | `batch_size` | A count opens no cursor. |
| `distinct` | `batch_size` | `distinct` opens no cursor. |
| `aggregate` | `batch_size` | The aggregation of a query takes only its database, session, `collation`, `hint` and `max_time_ms`. |
| `frame` | `batch_size` | The frame of a query takes only its database, session, `collation`, `hint` and `max_time_ms`. |
| `distinct` | `projection` | The values are read from the stored field, not from a model. |
| `distinct` | `ignore_cache` | `distinct` does not use the query cache. |
| `distinct` | `sort` | `distinct` ignores the sort of the query: MongoDB's command has no paging. |
| `distinct` | `skip` | `distinct` ignores the skip of the query: MongoDB's command has no paging. |
| `distinct` | `limit` | `distinct` ignores the limit of the query: MongoDB's command has no paging. |
| `paginate` | `ignore_cache` | A page is read from the database without the query cache. |
| `paginate.after` | `ignore_cache` | A page is read from the database without the query cache. |
| `paginate` | `skip` | The window of the page replaces the skip of the query: the last call wins. |
| `paginate` | `limit` | The window of the page replaces the limit of the query: the last call wins. |
| `paginate.after` | `skip` | The window of the page replaces the skip of the query: the last call wins. |
| `paginate.after` | `limit` | The window of the page replaces the limit of the query: the last call wins. |

On a query that follows links the same pairs hold, except `count` with `sort`, `exists` with `sort` and `limit`, `find_one.count` with `sort` and `find_one.exists` with `limit`: there the call is a pipeline, and the pipeline keeps the option.
