# Flask

Flask views are sync, Beanie is async. `beanie.sync.run()` is the bridge: it keeps one event loop in a background thread of the process, sends your coroutine there and waits for the answer. The client is made on that loop, and every request uses it.

```python
from flask import Flask, request
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie.sync import run


class Product(Document):
    name: str
    price: float


async def connect():
    mongo = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(database=mongo.shop, document_models=[Product])


def create_app():
    run(connect())

    app = Flask(__name__)

    @app.post("/products")
    def create():
        product = run(Product(**request.json).insert())
        return {"id": str(product.id)}, 201

    @app.get("/products/<product_id>")
    def read(product_id):
        product = run(Product.get(product_id))
        if product is None:
            return {"error": "not found"}, 404
        return product.model_dump(mode="json")

    return app
```

Run it with `flask --app "module:create_app" run`, or with gunicorn `gunicorn "module:create_app()"`.

Notes:

- **One loop, not `asyncio.run()` per request.** Every `asyncio.run()` makes a new loop and closes it, and the client cannot move between loops. With one loop that lives as long as the process, all requests share one client and one connection pool.
- **Make the client in the process that serves.** With gunicorn, do not use `--preload`: a client made before the fork is broken in the workers. The bridge itself is safe, a worker starts its own loop at its first `run()`. Without `--preload` each worker calls `create_app()` itself.
- **Do not use Flask's own `async def` views** (the `flask[async]` extra). It runs each async view on a loop of its own, and Beanie's client is bound to one loop. Write sync views and call `run()`.
- Do not call `run()` from code that already runs in an event loop, and not on the bridge loop itself. It would wait for itself forever, so Beanie raises `SyncBridgeError`.
- Use `model_dump(mode="json")` to answer with a document. It turns `id` and dates into text.
- The same bridge serves Celery and Dramatiq workers, see [Other task queues](other-queues.md).

## Several calls in one trip

`run_all()` sends several independent calls to the loop together and returns the results in the order given. It is faster than one `run()` for each call: 10 `find_one` calls take about 2.8 ms instead of 6.5 ms.

```python
from beanie.sync import run_all

user, orders = run_all(
    User.get(user_id), Order.find(Order.user == user_id).to_list()
)
```

It follows the rules of `run()`: not from async code, and `timeout=` cancels the calls that are not done and raises `TimeoutError`. If one call fails, its error is raised and the others are cancelled.

A call that goes over its `timeout` raises `SyncTimeoutError`, which is a `SyncBridgeError` (so a `BeanieError`) and also a `TimeoutError`; a call that ends right at the timeout gives its result. `stop()` from another thread cancels the calls that still run, and the thread that waits for one gets a `SyncBridgeError` ("the bridge was stopped while run() was running") and not a wait for ever.

You can write the same by hand with `asyncio.gather`. Put it in a function, because `gather()` must be created on the bridge loop:

```python
import asyncio


async def both():
    return await asyncio.gather(
        User.get(user_id), Order.find(Order.user == user_id).to_list()
    )


user, orders = run(both())
```

`run_all()` also cancels the other calls when one fails, which a plain `gather` does not.
