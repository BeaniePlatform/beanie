# Jupyter notebooks

A notebook kernel already runs an event loop, and a cell may use `await` at the top level. This changes two things:

- Write `await Score.find().to_list()` in a cell. Do not call `asyncio.run(...)`: it fails with `RuntimeError: asyncio.run() cannot be called from a running event loop`.
- All cells share one loop, so one client works for the whole notebook. Make it once, in the first cell.

**Make the client and call `init_beanie` in the first cell, close the old client if the cell runs again.**

## The first cell

```python
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie


class Score(Document):
    user_id: int
    points: int = 0


old = globals().get("client")
if old is not None:
    await old.close()

client = AsyncMongoClient("mongodb://localhost:27017")
await init_beanie(database=client.notebook, document_models=[Score])
```

The four lines that start with `old` are the guard. If a client from an earlier run exists, it is closed, then a new client is made and `init_beanie` runs on it. Run the cell again, or use "Run all", and the notebook still works.

Without the guard every run leaves one more open client with its own connection pool until the kernel stops.

## The next cells

Use `await` in every cell:

```python
await Score(user_id=1, points=3).insert()
await Score(user_id=2, points=5).insert()
```

```python
scores = await Score.find().sort(-Score.points).to_list()
scores
```

If you change the model class, run the first cell again so that `init_beanie` sees the new class.

## A table for the notebook

Cut the data in the database and take the small result into a table. `to_pandas()`, `to_polars()`, and `to_arrow()` need their library (and unwrap any `Sensitive[T]` values via `.reveal()`), see [Frame](../frame/index.md#pandas-polars-and-arrow):

=== "pandas"

    ```python
    from beanie import agg

    await (
        Score.find().frame()
        .group_by(Score.user_id)
        .agg(total=agg.Sum(Score.points))
        .to_pandas()
    )
    ```

=== "polars"

    ```python
    from beanie import agg

    await (
        Score.find().frame()
        .group_by(Score.user_id)
        .agg(total=agg.Sum(Score.points))
        .to_polars()
    )
    ```

The last line of a cell is shown by the notebook as a table.

## Running exported admin notebooks

If you exported a `.ipynb` file from the Beanie admin panel, its first cell calls `await beanie.notebook.setup()`, which reads `BEANIE_NOTEBOOK_URI` and `BEANIE_NOTEBOOK_MODELS` to connect and initialize your models in an external Jupyter kernel. See [`setup()`: the same cell in the panel and outside it](admin-notebook.md#setup-the-same-cell-in-the-panel-and-outside-it).

## Kernel restart

The client lives in the kernel. When you restart the kernel, the client and its connections go away with it, and the database is not touched. Run the first cell again and continue. Nothing needs to be closed by hand.

## Not in a notebook

In a plain script there is no running loop. Use `asyncio.run(main())` there, or `beanie.sync.run()` (see [Flask](flask.md)) if the code is not async. The `await` at the top level works only in a notebook (and in `python -m asyncio`).
