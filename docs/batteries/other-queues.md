# Other task queues

Beanie has [its own queue](queue.md) on MongoDB. If you already run Celery, Arq, Taskiq or Dramatiq, use them: Beanie does not get in the way. There is one rule, and it is the same for all four:

**Start Beanie once in each worker process, and keep one client there.**

pymongo's async client belongs to the event loop where it is first used. So the worker creates the client and calls `init_beanie` when the process starts, and closes the client when it stops. Never create it at import time: Celery and Dramatiq fork their workers after your module is imported, and a client made before the fork is broken in the child.

| Queue | Tasks are | Start Beanie in | Needs the sync bridge |
|---|---|---|---|
| [Arq](#arq) | `async def` | `on_startup` | no |
| [Taskiq](#taskiq) | `async def` | `WORKER_STARTUP` event | no |
| [Celery](#celery) | `def` | `worker_process_init` signal | yes |
| [Dramatiq](#dramatiq) | `def` | `after_process_boot` of a middleware | yes |

The examples use this document:

```python
from beanie import Document


class Order(Document):
    number: int
    paid: bool = False
```

## Async queues: Arq and Taskiq

The tasks are coroutines, the worker already has an event loop, so you only start Beanie in the startup hook.

### Arq

```python
from arq.connections import RedisSettings
from pymongo import AsyncMongoClient

from beanie import init_beanie


async def startup(ctx):
    ctx["mongo"] = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(database=ctx["mongo"].shop, document_models=[Order])


async def shutdown(ctx):
    await ctx["mongo"].close()


async def mark_paid(ctx, number: int) -> bool:
    order = await Order.find_one(Order.number == number)
    if order is None:
        return False
    await order.set({Order.paid: True})
    return True


class WorkerSettings:
    functions = [mark_paid]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings()
```

Run it with `arq module.WorkerSettings`. Enqueue from anywhere with `await redis.enqueue_job("mark_paid", 1)`.

### Taskiq

```python
from pymongo import AsyncMongoClient
from taskiq import TaskiqEvents, TaskiqState
from taskiq_redis import ListQueueBroker

from beanie import init_beanie

broker = ListQueueBroker("redis://localhost")


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def startup(state: TaskiqState) -> None:
    state.mongo = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(database=state.mongo.shop, document_models=[Order])


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def shutdown(state: TaskiqState) -> None:
    await state.mongo.close()


@broker.task
async def mark_paid(number: int) -> bool:
    order = await Order.find_one(Order.number == number)
    if order is None:
        return False
    await order.set({Order.paid: True})
    return True
```

Run it with `taskiq worker module:broker`. The broker here needs `pip install taskiq-redis`. The startup event runs in workers only, a process that just sends tasks starts Beanie its own way.

## Sync queues: Celery and Dramatiq

The tasks are plain functions, but Beanie is async. `beanie.sync` is the bridge: `run()` sends a coroutine to one event loop that lives in a background thread of the worker process and waits for the answer.

```python
from beanie.sync import run, stop
```

The loop starts at the first `run()`. After a fork the child starts its own loop, so you need no start hook. `stop()` ends the loop and runs by itself at exit. Call it yourself only after you close the client. `run(coro, timeout=5)` cancels the coroutine and raises `TimeoutError` when it takes longer.

Why one loop and not `asyncio.run()` in each task: every `asyncio.run()` makes a new loop and closes it, and the client cannot move between loops. With one loop that lives as long as the worker, all tasks share one client and one connection pool.

Do not call `run()` from code that already runs inside an event loop, and do not call it on the bridge loop itself: it would wait for itself forever. Beanie raises `SyncBridgeError` there. In async code use `await` directly.

`run()` takes something to await. `run(42)` and `run(User.find())` raise `SyncBridgeError` with the hint to end a query with `.to_list()` or `.first_or_none()`, before anything is sent to the loop. `run_all(a, 42)` names the argument that is not awaitable (`argument 2`) and runs none of the others.

For several independent calls in one task, use `run_all(a, b)` from `beanie.sync`. It sends them to the loop in one trip, returns the results in the order given, and is faster than one `run()` per call. See [Flask](flask.md#several-calls-in-one-trip).

### Celery

```python
from celery import Celery
from celery.signals import worker_process_init, worker_process_shutdown
from pymongo import AsyncMongoClient

from beanie import init_beanie
from beanie.sync import run, stop

app = Celery("shop", broker="redis://localhost")
mongo = None


async def connect():
    global mongo
    mongo = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(database=mongo.shop, document_models=[Order])


@worker_process_init.connect
def start_beanie(**_):
    run(connect())


@worker_process_shutdown.connect
def stop_beanie(**_):
    run(mongo.close())
    stop()


@app.task
def mark_paid(number: int) -> bool:
    async def work():
        order = await Order.find_one(Order.number == number)
        if order is None:
            return False
        await order.set({Order.paid: True})
        return True

    return run(work())
```

`worker_process_init` runs in every child process of the default `prefork` pool, after the fork, which is exactly where the client must be made. With `--pool=solo` or `--pool=threads` that signal does not fire. Use `worker_init` and `worker_shutdown` instead.

### Dramatiq

```python
import dramatiq
from dramatiq.middleware import Middleware
from pymongo import AsyncMongoClient

from beanie import init_beanie
from beanie.sync import run, stop

mongo = None


async def connect():
    global mongo
    mongo = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(database=mongo.shop, document_models=[Order])


class BeanieMiddleware(Middleware):
    def after_process_boot(self, broker):
        run(connect())

    def after_worker_shutdown(self, broker, worker):
        run(mongo.close())
        stop()


broker = dramatiq.get_broker()
broker.add_middleware(BeanieMiddleware())


@dramatiq.actor
def mark_paid(number: int) -> bool:
    async def work():
        order = await Order.find_one(Order.number == number)
        if order is None:
            return False
        await order.set({Order.paid: True})
        return True

    return run(work())
```

## Good to know

- **Producer and worker are separate.** The process that only sends tasks (a web app) starts Beanie its own way, for example in the FastAPI lifespan. The hooks above are only for workers.
- **Pass ids, not documents.** Send `order.id` (as a string) in the task arguments and load the document in the task. The queue serializes arguments, and a document that was loaded a minute ago may be stale when the task runs.
- **Tests.** Celery has `task_always_eager = True`, Taskiq has `InMemoryBroker`, Dramatiq has `StubBroker`. They run your task code in the test process, so call the startup hook yourself first.
- **Notebooks.** A notebook has its own loop and its own rules, see [Jupyter notebooks](jupyter.md).
