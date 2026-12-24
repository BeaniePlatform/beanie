# Sync code

Beanie 3 has no sync version. Bunnet, the sync library that Beanie 1.x pointed to, is not developed any more, so it is not the way for new code. Sync code (a Flask view, a script, a Celery task, a management command) uses the bridge `beanie.sync`: it keeps one event loop in a background thread of the process, sends your call there and waits for the answer.

## run()

`run(awaitable)` runs one Beanie call and returns its result. The first call starts the loop, every later call uses it, so all of them share one client and one pool of connections.

```python sync
from pymongo import AsyncMongoClient

from beanie import Document, DocumentConfig, init_beanie
from beanie.sync import run, stop


class Note(Document):
    text: str

    beanie_config = DocumentConfig(name="sync_page_notes")


async def connect():
    client = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(database=client.shop, document_models=[Note])
    return client


client = run(connect())

run(Note(text="hello").insert())
print(run(Note.find().count()))
```

Do not call `run()` from async code (use `await` there) and not from the bridge loop itself: both raise `SyncBridgeError` (from `beanie.exceptions`), and the call is not sent. `run()` takes something to await: `run(42)` and `run(Note.find())` (a query that is not ended) raise `SyncBridgeError` too, with a hint to end the query with `.to_list()` or `.first_or_none()`.

`timeout` is a keyword argument in seconds. Its default is `None`: no limit, `run()` waits as long as the call takes. With `timeout=2.5` a call that takes longer is cancelled and `SyncTimeoutError` is raised. It is also a `TimeoutError`, so `except TimeoutError` catches it.

## run_all()

`run_all(*calls)` sends several independent calls in one trip to the loop and returns the results in the order given. It is faster than one `run()` for each call.

```python sync
from beanie.sync import run_all

first, notes = run_all(Note.find_one(), Note.find().to_list())
```

If one call fails, its error is raised and the others are cancelled. `run_all` takes the same keyword `timeout` as `run()` (default `None`, no limit): when it runs out, the calls that are not done are cancelled and `SyncTimeoutError` is raised. A value that is not awaitable, such as `run_all(Note.find_one(), 42)`, raises `SyncBridgeError` that names the argument (`argument 2`), and none of the calls is sent.

## stop()

At exit the bridge stops by itself. A worker that must close the client first does it so:

```python sync
run(client.close())
stop()
```

The next `run()` starts a new loop.

## What to use instead of Bunnet

| You have | Use |
|---|---|
| a Flask app | [Flask](../batteries/flask.md): `run()` in the views |
| a Celery or another queue worker | [Other queues](../batteries/other-queues.md): the table says which ones need the bridge |
| a script or a management command | `run()` as above |
| code that can be async | `await` the calls and drop the bridge |
