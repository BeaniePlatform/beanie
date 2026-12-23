# Reading large documents

Beanie 2 had a `lazy_parse=True` option for queries. It is gone in Beanie 3. This page explains why, and how to do the same jobs with projections and a few other tools.

## Why lazy parsing was removed

Lazy parsing delayed the validation of each field until you read it. It cost every document something, and it did not behave exactly like a normal query.

- It cost every document, not only the lazy ones. All documents shared a Python-level attribute hook, so each attribute read took about 250 ns instead of about 50 ns. Without the hook, reading a field of a document is about 5 times faster. That helps every program, not only the code that used `lazy_parse`.
- Lazy documents did not validate the same way. A field typed with `DecimalAnnotation` raised an error when read lazily. A `model_validator(mode="after")` ran once for each field you touched instead of once. Errors showed up at the first read of a field, often far from the query, and not when the query ran.
- A lazy document had no saved state, so [state management](state-management.md) could not tell what changed in it. A save parsed all fields anyway.

Removing it made normal reads simpler and faster. The numbers are at the end of this page.

## Read only the fields you need

When you know which fields you need, ask MongoDB for only those. Describe them with a Pydantic model and pass it as `projection_model`:

```python
from pydantic import BaseModel

from beanie import Document


class Row(BaseModel):
    a: int
    b: str


class Report(Document):
    title: str
    owner: str
    rows: list[Row] = []


class ReportHeader(BaseModel):
    title: str
    owner: str


headers = await Report.find(
    Report.owner == "ann", projection_model=ReportHeader
).to_list()
```

MongoDB does not send `rows` at all. It never crosses the network, is never decoded and is never validated. This is stronger than lazy parsing, which still received and decoded the whole document and only skipped validation.

Measured on documents of about 1 MB (10 000 rows each), reading 2 small fields of 20 documents:

| Way | Time per document |
|---|---|
| normal query, all fields | about 140 ms |
| `lazy_parse=True` | about 30 ms |
| projection with 2 fields | 0.1 ms |

## You do not know in advance which documents need which fields

This was the main reason to use lazy parsing: a large result, and during processing only some documents turn out to need the heavy fields. Use two steps:

```python
from pydantic import Field

from beanie.fields import PydanticObjectId
from beanie.operators import In


class ReportHeader(BaseModel):
    id: PydanticObjectId = Field(alias="_id")
    title: str


# 1. a light view of everything
headers = await Report.find(
    Report.owner == "ann", projection_model=ReportHeader
).to_list()

# 2. the full document only for those you need
wanted = [h.id for h in headers if needs_details(h)]
reports = await Report.find(In(Report.id, wanted)).to_list()
```

The projection model needs the id so you can fetch the full documents later. Declare it with the stored name: `id: PydanticObjectId = Field(alias="_id")`. Without the alias, validation fails with "Field required". The cost is one more query, and only for the documents that need details.

If you need documents one at a time, you can also loop over the query. This keeps one batch in memory instead of the whole list:

```python
async for report in Report.find(Report.owner == "ann"):
    ...
```

## What a projection cannot do

- You get instances of the projection model, not documents. They have no `save()` and no state management. To change a document, fetch it with `get()` or `find_one()` and edit the full document.
- A projection model validates like any Pydantic model. A field typed `DecimalAnnotation` works in it too.

## Reading millions of documents

A bulk read creates a lot of Python objects, and Python's garbage collector runs again and again while it does. On a read of 5000 products against a local MongoDB, the collector accounts for about 9.6 percent of the time, and switching it off for the duration of the read makes the whole read 14.6 percent faster.

Beanie does not do this for you. The garbage collector belongs to the whole process, so changing it inside a library would change your program in ways you did not ask for. Here are the options, from the safest to the most local. They are recipes for your own code.

### Freeze what you already have

After the application has started and everything is imported, tell the collector to stop looking at the objects that exist now. They live as long as the process anyway:

```python
import gc

gc.collect()
gc.freeze()
```

Every later collection skips them, so a collection costs less when the program holds a lot of long-lived data (models, caches, settings). Call it once, at the end of startup. If your server forks its workers from one parent (for example gunicorn with `preload_app`), call it in the parent before forking.

### Run the collector less often

The collector starts a pass when the number of new objects passes a threshold. A bulk read creates many objects at once, so a higher first threshold means fewer passes:

```python
import gc

first, second, third = gc.get_threshold()
gc.set_threshold(first * 50, second, third)
```

Do this once at startup. The cost is memory: garbage that is part of a reference cycle waits longer before it is freed.

### Pause it around your own big load

For one batch job that reads a lot and then ends, you can switch the collector off for the duration of the load and restore what it was before:

```python
import gc
from contextlib import contextmanager


@contextmanager
def no_gc():
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


with no_gc():
    products = await Product.find_all().to_list()
```

Three things to know before you use it:

- It is global. While it is switched off, every other task and thread in the process runs without the collector too. Use it in a script or a batch worker, not in a web server that handles other requests meanwhile.
- Memory grows until you enable it again, because cycles are not freed. Keep the paused part short and bounded, for example one chunk of a big read, not the whole job.
- Put back what was there. If your program had disabled the collector on purpose, the code above leaves it disabled.

### Split a big read across processes

A single process validates documents at one core's speed (about 25 microseconds per document for a small model). For a read of tens of millions of documents, split the `_id` range and give each range to its own process, each with its own client:

```python
from pydantic import BaseModel, Field

from beanie.fields import PydanticObjectId


class IdOnly(BaseModel):
    id: PydanticObjectId = Field(alias="_id")


async def id_ranges(parts: int, total: int) -> list[PydanticObjectId]:
    """The ids that cut the collection into `parts` equal ranges."""
    size = total // parts
    cuts = []
    for index in range(1, parts):
        rows = (
            await Product.find()
            .sort("_id")
            .skip(index * size)
            .limit(1)
            .project(IdOnly)
            .to_list()
        )
        cuts.append(rows[0].id)
    return cuts
```

A process then reads `Product.find(Product.id >= start, Product.id < end)` for each pair of neighbouring cuts. The first range has no lower bound and the last one has no upper bound, so the ranges do not overlap and together cover everything. Each cut uses `skip`, which walks the index up to that position, so finding the cuts takes longer on a bigger collection. Do it once and keep the cuts.

### Do not build models when you only count, sum, or export

If the result goes into a total, a chart or an export, you do not need models at all. Ask for the fields you need with a projection (see "Read only the fields you need"), read raw PyMongo dicts with `.raw()`, or let MongoDB do the work with an aggregation. Not creating a model is faster than creating it faster.

=== "Raw dicts (.raw())"

    ```python
    rows = (
        await Report.find(Report.year == 2026)
        .raw({"title": 1, "owner": 1})
        .to_list()
    )
    # [{"_id": ..., "title": "...", "owner": "..."}, ...]
    ```

    `FindMany.raw(projection=...)` and `FindOne.raw(projection=...)` bypass Pydantic model validation and decoding altogether, returning raw PyMongo `dict` rows (while still applying model scope such as soft-delete filtering and class-family scope). Combining `.raw()` with `on_error=OnError.COLLECT` raises `QueryError` because `.raw()` performs no model decoding.

=== "Projection model"

    ```python
    rows = (
        await Report.find(Report.year == 2026).project(ReportSummary).to_list()
    )
    ```

=== "Aggregation"

    ```python
    totals = await Report.aggregate(
        [{"$group": {"_id": "$owner", "n": {"$sum": 1}}}]
    ).to_list()
    ```

## The numbers

Measured on a local MongoDB, Python 3.13, pydantic 2.12. Same script before and after the removal, two runs each (the range is the two runs). Documents of about 1 MB have 10 000 rows each.

| What | Beanie 2 style (with LazyModel) | Without LazyModel |
|---|---|---|
| read one field of a `Document` | 236 to 293 ns | 45 to 50 ns |
| create a small `Document` | 6.1 to 7.1 us | 3.1 to 4.1 us |
| read a small document from the database | 23 to 30 us | 18 us |
| read a document of about 1 MB | 163 to 196 ms | 145 to 168 ms |
| insert a document of about 1 MB | 124 to 150 ms | 134 to 139 ms (no difference) |

Reading a field and creating a document are several times faster. Reading from the database improves less, because most of that time is the network and MongoDB itself. Writes did not change.
