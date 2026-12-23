# Task queue

A queue of tasks kept in MongoDB. A task is a Beanie document: you push it, a worker takes it, runs it and marks it finished or failed. It has priorities, dependencies between tasks, tasks that start at a given time or repeat, and workers that run in separate processes.

```python
from beanie.queue import Task, Worker


class SendEmail(Task):
    to: str

    async def run(self):
        print("sending to", self.to)


await SendEmail(to="a@example.com").push()  # producer

worker = Worker(task_classes=[SendEmail])
await worker.start()  # consumer, runs until worker.stop()
```

There is nothing to install. The queue is part of Beanie:

```python
from beanie.queue import Task
```

The `queue` extra (`pip install "beanie[queue]"`) is kept so that old install lines work. It adds no packages. If you used the separate `beanie-batteries-queue` package, see [Moving from the old package](#moving-from-the-old-package).

Already use Celery, Arq, Taskiq or Dramatiq? Beanie works inside their workers, see [Other task queues](other-queues.md).

Task classes are documents, so list them in `init_beanie`:

```python
await init_beanie(database=db, document_models=[SendEmail])
```

## A task

```python
from beanie.queue import Task


class SimpleTask(Task):
    s: str
```

A task has three fields of its own: `state` (`CREATED`, `RUNNING`, `FINISHED`, `FAILED`), `priority` (`LOW`, `MEDIUM`, `HIGH`, default `MEDIUM`) and `created_at`.

### Push and pop

```python
from beanie.queue import State

# producer
task = SimpleTask(s="test")
await task.push()

# consumer
task = await SimpleTask.pop()      # None if nothing is waiting
assert task.state == State.RUNNING
# ... do the work ...
await task.finish()
```

`pop()` finds the first waiting task and switches it from `CREATED` to `RUNNING` in one atomic update. Two consumers never get the same task: the one that loses the race looks again.

`finish()` and `fail()` are not called for you when you use `pop()` yourself. A task that is never finished or failed stays `RUNNING`. `finish()` and `fail()` change only the state, with one conditional update: a task that was deleted while it ran is not written again, fields that another process changed are kept, a task that is already finished or failed is not overwritten, and a warning is logged when nothing matched.

`await SimpleTask.is_empty()` tells whether any task is waiting.

### Loop over the queue

```python
async for task in SimpleTask.queue():
    await task.finish()
```

`queue()` waits for new tasks when it is empty, so the loop does not end by itself. Use `break`, or give it a stop event (see [Stop](#stop)).

### Priority

Tasks come out in the order `HIGH`, `MEDIUM`, `LOW`, and by creation time inside one priority.

```python
from beanie.queue import Priority

await SimpleTask(s="later", priority=Priority.LOW).push()
await SimpleTask(s="first", priority=Priority.HIGH).push()

task = await SimpleTask.pop()
assert task.s == "first"
```

`Priority` is an `IntEnum`: its values are the stored numbers 1, 2 and 3, so `Priority.LOW == 1` is true and a task can be written with the number.

### Dependencies

A task can wait for other tasks. Mark a link field with `dependency_type` in `json_schema_extra`:

```python
from pydantic import Field

from beanie.fields import Link
from beanie.queue import DependencyType, Task


class Download(Task):
    url: str


class Parse(Task):
    url: str
    download: Link[Download] | None = Field(
        default=None,
        json_schema_extra={"dependency_type": DependencyType.DIRECT},
    )
```

```python
download = Download(url="https://example.com/a.csv")
await download.push()
await Parse(url="https://example.com/a.csv", download=download).push()

assert await Parse.pop() is None      # the download is not finished yet

await download.finish()
assert await Parse.pop() is not None
```

| Type | The task is free when |
|---|---|
| `DIRECT` | one linked task is finished (or there is no link) |
| `ALL_OF` | every task in a list of links is finished (or the list is empty) |
| `ANY_OF` | at least one task in a list of links is finished (or the list is empty) |

`ALL_OF` and `ANY_OF` go on a `list[Link[...]]` field. One task can have several such fields, with different types.

```python
class Report(Task):
    sources: list[Link[Download]] = Field(
        default_factory=list,
        json_schema_extra={"dependency_type": DependencyType.ALL_OF},
    )
```

A task whose dependency fails is never free. It waits until you deal with it.

### Scheduled and repeating tasks

`ScheduledTask` has `run_at` (UTC, default now) and `interval` (seconds, optional). It is free to run only from `run_at`.

```python
from datetime import datetime, timedelta, timezone

from beanie.queue import ScheduledTask


class Cleanup(ScheduledTask):
    async def run(self):
        ...


at = datetime.now(timezone.utc) + timedelta(hours=1)
await Cleanup(run_at=at).push()                 # once, in an hour
await Cleanup(run_at=at, interval=3600).push()  # every hour
```

When a repeating task is taken, Beanie creates the next one right away with a new `created_at` and the next time of its schedule that is still to come: `run_at + interval` when the task is on time. After a long stop (no worker, the process was down) the task runs once, and the next one is the first time of the old schedule after now, so a stop of a day does not make a run for every missed interval. The next one is created when the task is taken, not when it ends, so a task that runs longer than its interval overlaps with the next.

### Expire time

Tasks are not deleted when they end. A MongoDB TTL index on `created_at` removes a task 24 hours after it was **created**, but only when its state is `FINISHED` or `FAILED`. A task that is `CREATED` or `RUNNING` is never removed, however long it waits. (The time counts from `created_at`, so a task that waited a day and then finished is removed at once.)

To change the time, give the class its own list of indexes. A `Settings` of a task class always inherits `Task.Settings`, for example `class Settings(Task.Settings)`. A class whose `Settings` does not inherit it would lose the indexes of `Task`, so `init_beanie` refuses it with the hint "Settings of Plain must inherit Task.Settings."

The `indexes` of your `Settings` **replace** the list of `Task`, they are not added to it. Keep the first index of `Task` (the one `pop()` uses) and write the expire index again with your own time:

```python
from pymongo import ASCENDING, IndexModel

from beanie.queue import State, Task


class LongLived(Task):
    s: str

    class Settings(Task.Settings):
        indexes = [
            Task.Settings.indexes[0],
            IndexModel(
                [("created_at", ASCENDING)],
                expireAfterSeconds=7 * 86400,
                partialFilterExpression={
                    "state": {
                        "$in": [State.FINISHED.value, State.FAILED.value]
                    }
                },
            ),
        ]
```

Without the `partialFilterExpression` the index would remove tasks of every state, also the ones that still wait or run. A list such as `[("created_at", ASCENDING), ("expireAfterSeconds", 604800)]` is a plain index on two fields, not an expire time: `expireAfterSeconds` is an option of the index and goes in `IndexModel`.

You can also delete finished tasks yourself with `delete()`.

## Queue

`queue()` also runs the tasks for you: it takes a task, calls its `run()`, and marks it `FINISHED`. If `run()` raises, the error is logged and the task is marked `FAILED`.

```python
class Resize(Task):
    path: str

    async def run(self):
        ...    # the work


queue = Resize.queue()
await queue.start()     # runs until queue.stop()
```

`start()` never returns while the queue runs. To do something else in the same process, run it as a task: `asyncio.create_task(queue.start())`.

A queue handles one task class. A queue cannot be started twice at once (`QueueStartedError`). `start()` refuses a task class that has no `run()` (`UsageError`): such a task would be taken and marked finished with nothing done.

### Stop

```python
queue.stop()
```

The queue stops after the task it is running now, and within a fraction of a second even when it is sleeping. A stopped queue can be started again. A `stop()` that comes before `start()` (for example `worker.stop()` right after `asyncio.create_task(worker.start())`) is kept: that `start()` ends at once, and the next one runs. If the database is away for a while, a database error in `pop()` is logged and the queue asks again after `sleep_time`; it does not end.

You can also pass `stop_event`, any object with `is_set()` (`threading.Event`, `multiprocessing.Event`). The queue stops when it is set.

### Check interval

```python
queue = Resize.queue(sleep_time=60)  # look for new tasks every 60 seconds
```

The default is 1 second. It is how long the queue waits when it finds nothing.

## Worker

A worker runs the queues of several task classes side by side.

```python
from beanie.queue import Worker

worker = Worker(task_classes=[Resize, SendEmail], sleep_time=5)
await worker.start()
```

`worker.stop()` stops all its queues.

## Runner

A runner starts workers in separate processes. Use it when the tasks use a lot of CPU and you want all cores.

```python
from beanie.queue import Runner


async def init():
    client = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(
        database=client.my_db, document_models=[Resize, SendEmail]
    )


if __name__ == "__main__":
    runner = Runner(
        task_classes=[Resize, SendEmail],
        worker_count=4,
        sleep_time=5,
        init=init,
    )
    runner.start()      # blocks until the workers end, Ctrl+C stops them
```

A new process has no database connection, so give the runner `init`: an async function that calls `init_beanie`. It must be defined at the top level of a module (it is sent to the new processes), and it runs once in each of them. Keep the `if __name__ == "__main__":` guard: on Windows and macOS a new process imports your file again.

| Argument | Meaning |
|---|---|
| `worker_count` | number of processes, default 1 |
| `sleep_time` | seconds to wait when a queue is empty, default 1 |
| `init` | async function that connects the process to the database |

`runner.start()` while the workers of that runner are alive raises `QueueStartedError`; call `runner.stop()` first. `runner.stop()` sets the stop event of every worker and waits up to 30 seconds for each process; a process that is still alive then is ended, and the runner can be started again. `runner.start(run_indefinitely=False)` starts the processes and returns. `runner.check_status()` tells whether any is alive, and `runner.stop()` stops them and waits for them to end.

## What it does not do

- A task that is `RUNNING` when its worker dies stays `RUNNING`. Nothing takes it back. Check for old `RUNNING` tasks yourself if that matters.
- A `FAILED` task is not retried. Push it again, or set its `state` back to `CREATED`.
- Delivery is "at most once": a task is taken by exactly one worker, and not given again.

## Moving from the old package

The separate package `beanie-batteries-queue` is replaced by `beanie.queue`.

| Old | New |
|---|---|
| `from beanie_batteries_queue import Task, Runner, ...` | `from beanie.queue import Task, Runner, ...` |
| `Field(dependency_type=DependencyType.ALL_OF)` | `Field(json_schema_extra={"dependency_type": DependencyType.ALL_OF})` |
| `ScheduledTask` was not exported | `from beanie.queue import ScheduledTask` |
| `Runner(...)` in a new process had no connection | `Runner(..., init=init)` |
| `datetime.utcnow()` naive times | UTC times with a time zone |
| a repeating task copied `created_at` | the next task gets a new `created_at` |
| errors in `run()` were swallowed | they are logged |

Remove `beanie-batteries-queue` from your requirements.
