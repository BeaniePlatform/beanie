# UI apps (NiceGUI, Reflex, Textual)

NiceGUI, Reflex and Textual start their own event loop and their own server (or screen). You do not write `asyncio.run` for them. Each has a startup hook and a shutdown hook, and that is where Beanie goes. The rule is the same as for [other task queues](other-queues.md):

**Make one client in the startup hook, call `init_beanie` there, close the client in the shutdown hook.**

Never make the client at import time. pymongo's async client belongs to the loop where it is first used, and these frameworks create that loop after your module is imported.

The examples use this document:

```python
from beanie import Document


class Score(Document):
    name: str
    points: int = 0
```

NiceGUI and Reflex need Python 3.11 or newer. Two points hold for all three:

- **Do not block the loop.** A query is awaited, so the UI stays alive while it runs. What blocks is synchronous work, such as a big loop over thousands of documents in Python. Do that in the database (an aggregation, see [Frame](../frame/index.md)) or in chunks.
- **One client serves all users.** NiceGUI and Reflex serve many browsers from one process. Make the client once, in the startup hook, not per page or per user. Textual is one user in one terminal, so there is one client anyway.

## NiceGUI

NiceGUI's `app` is a FastAPI application. `app.on_startup` and `app.on_shutdown` take a sync or async function. Register them before `ui.run()`. `app.state` is a good place for the client.

```python
from nicegui import app, ui
from pymongo import AsyncMongoClient

from beanie import init_beanie


async def startup() -> None:
    app.state.mongo = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(
        database=app.state.mongo.shop, document_models=[Score]
    )


async def shutdown() -> None:
    await app.state.mongo.close()


app.on_startup(startup)
app.on_shutdown(shutdown)


@ui.page("/")
async def index() -> None:
    label = ui.label("Points: 0")

    async def award() -> None:
        score = await Score.find_one(Score.name == "demo")
        if score is None:
            score = await Score(name="demo").insert()
        await score.inc({Score.points: 1})
        label.text = f"Points: {score.points}"

    ui.button("+1", on_click=award)


if __name__ in {"__main__", "__mp_main__"}:
    ui.run()
```

An async page function and an async `on_click` run on the same loop as the startup hook, so they use the same client. When NiceGUI restarts (auto reload), the shutdown hook runs and the startup hook runs again.

## Reflex

Reflex has no `on_startup` function. It has lifespan tasks: `app.register_lifespan_task(...)`. A lifespan task can be an async context manager: the code before `yield` runs at startup, the code after it runs at shutdown. That is the shape of a Beanie setup.

```python
import contextlib

import reflex as rx
from pymongo import AsyncMongoClient

from beanie import init_beanie


@contextlib.asynccontextmanager
async def beanie_lifespan():
    mongo = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(database=mongo.shop, document_models=[Score])
    try:
        yield
    finally:
        await mongo.close()


class ScoreState(rx.State):
    points: int = 0

    @rx.event
    async def award(self):
        score = await Score.find_one(Score.name == "demo")
        if score is None:
            score = await Score(name="demo").insert()
        await score.inc({Score.points: 1})
        self.points = score.points


def index() -> rx.Component:
    return rx.vstack(
        rx.text(f"Points: {ScoreState.points}"),
        rx.button("+1", on_click=ScoreState.award),
    )


app = rx.App()
app.add_page(index)
app.register_lifespan_task(beanie_lifespan)
```

An async event handler of a state runs on the loop of the Reflex backend, the same loop as the lifespan task, so it uses the client made there. Keep plain values (numbers, strings, lists, dictionaries) in the state, and keep the client and Beanie documents out of it: the state is kept per user.

## Textual

A Textual `App` has `on_mount` and `on_unmount`. Both can be async. `on_mount` runs after the app starts, on its loop, and `on_unmount` runs when it stops.

```python
from pymongo import AsyncMongoClient
from textual.app import App
from textual.widgets import Label

from beanie import init_beanie


class ShopApp(App):
    BINDINGS = [("a", "award", "Award")]

    def compose(self):
        yield Label("0", id="points")

    async def on_mount(self) -> None:
        self.mongo = AsyncMongoClient("mongodb://localhost:27017")
        await init_beanie(database=self.mongo.shop, document_models=[Score])

    async def on_unmount(self) -> None:
        await self.mongo.close()

    async def action_award(self) -> None:
        score = await Score.find_one(Score.name == "demo")
        if score is None:
            score = await Score(name="demo").insert()
        await score.inc({Score.points: 1})
        self.query_one("#points", Label).update(str(score.points))


ShopApp().run()
```

Press `a` to add a point. For long work in a handler, use a Textual worker (`self.run_worker(coro)`) so that the screen keeps redrawing.

## Tests

You need no browser and no terminal. Call the startup hook and a handler as plain coroutines. For Textual, its own test driver `app.run_test()` starts the app without a terminal and `pilot.press("a")` presses a key.
