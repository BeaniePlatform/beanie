# Click and Typer commands

This page is about **your own** command line tool, written with Click or Typer, that uses Beanie. The `beanie` command that comes with Beanie (migrations, `inspect`, the admin panel and the rest) is on [the page of the `beanie` command](../project/commands.md).

A Click or Typer command is a plain function. There is no event loop, and Beanie is async. You have two ways to join them. Pick by how many times the process talks to MongoDB:

| Your command | Use |
|---|---|
| One command, one run, the process ends | `asyncio.run(main())` |
| A group of commands, a shared start, or a command that calls Beanie in several places | `beanie.sync.run()` |

The rule is the same as on the other pages of this section: **make one client, call `init_beanie` once, close the client when the process ends.** Never make the client at import time.

The examples use this document:

```python
from beanie import Document


class Product(Document):
    name: str
    price: float
```

## One command: `asyncio.run`

When a command does one job and exits, put everything in one `async def main()` and run it once. The client lives as long as `main`, and `finally` closes it.

```python
import asyncio

import click
from pymongo import AsyncMongoClient

from beanie import init_beanie


@click.command()
@click.option(
    "--connection-string",
    "uri",
    envvar="MONGODB_URI",
    default="mongodb://localhost:27017",
)
@click.argument("name")
@click.argument("price", type=float)
def add(uri: str, name: str, price: float) -> None:
    async def main() -> None:
        mongo = AsyncMongoClient(uri)
        try:
            await init_beanie(
                database=mongo.shop, document_models=[Product]
            )
            product = await Product(name=name, price=price).insert()
            click.echo(f"Added {product.id}")
        finally:
            await mongo.close()

    asyncio.run(main())


if __name__ == "__main__":
    add()
```

This is enough when the command runs once per process. It is simple and has nothing to learn. If you call `asyncio.run` twice in one process, the second call makes a new loop and the first client cannot be used there, so make the client inside `main`, as above, and do not keep it between calls.

## Several commands: the bridge

A group has many commands, and you want to start Beanie once, in the group, before any of them. The commands are sync functions, so they call `beanie.sync.run()`. It keeps one event loop in a background thread, and every `run()` uses it, so all of them share one client. See [Other task queues](other-queues.md) for how the bridge works.

=== "Click"

    ```python
    import click
    from pymongo import AsyncMongoClient

    from beanie import init_beanie
    from beanie.sync import run


    @click.group()
    @click.option(
        "--connection-string",
        "uri",
        envvar="MONGODB_URI",
        default="mongodb://localhost:27017",
    )
    @click.pass_context
    def cli(ctx: click.Context, uri: str) -> None:
        mongo = AsyncMongoClient(uri)
        run(init_beanie(database=mongo.shop, document_models=[Product]))
        ctx.call_on_close(lambda: run(mongo.close()))  # (1)!


    @cli.command()
    @click.argument("name")
    @click.argument("price", type=float)
    def add(name: str, price: float) -> None:
        product = run(Product(name=name, price=price).insert())
        click.echo(f"Added {product.id}")


    @cli.command("list")
    def list_products() -> None:
        for product in run(Product.find().sort(Product.name).to_list()):
            click.echo(f"{product.name}\t{product.price}")


    if __name__ == "__main__":
        cli()
    ```

    1. `ctx.call_on_close` runs when the command finishes (even on error), so the client is always closed cleanly. Use it instead of `try`/`finally`, because the group function returns before the subcommand runs.

=== "Typer"

    Typer is built on Click. Its `callback` is the group function and `typer.Context` is a Click context, so `call_on_close` works the same:

    ```python
    import typer
    from pymongo import AsyncMongoClient

    from beanie import init_beanie
    from beanie.sync import run

    app = typer.Typer()


    @app.callback()
    def main(
        ctx: typer.Context,
        uri: str = typer.Option(
            "mongodb://localhost:27017", envvar="MONGODB_URI"
        ),
    ) -> None:
        mongo = AsyncMongoClient(uri)
        run(init_beanie(database=mongo.shop, document_models=[Product]))
        ctx.call_on_close(lambda: run(mongo.close()))


    @app.command()
    def add(name: str, price: float) -> None:
        product = run(Product(name=name, price=price).insert())
        typer.echo(f"Added {product.id}")


    @app.command("list")
    def list_products() -> None:
        for product in run(Product.find().sort(Product.name).to_list()):
            typer.echo(f"{product.name}\t{product.price}")


    if __name__ == "__main__":
        app()
    ```

## Good to know

- **The group function runs for every command**, also for `add --help`. If the server is slow or down, even that help waits for it. `cli --help` does not start Beanie, because the group function does not run for it. If this matters, start Beanie inside the commands that need the database and leave the group function empty.
- **`run()` is for sync commands.** In async code use `await`: `run()` called there raises `SyncBridgeError`.
- **A call that takes too long.** `run(..., timeout=30)` cancels the call after 30 seconds and raises `SyncTimeoutError` (a subclass of both `TimeoutError` and `SyncBridgeError`).

## Tests

You need no terminal. Click has `click.testing.CliRunner` and Typer has `typer.testing.CliRunner`. Both call the command in your test process, and both close the context, so `call_on_close` runs. Write the test as a plain `def`, not `async def`: a command is sync code, and `asyncio.run` fails inside a running loop. Check the result with a sync `pymongo.MongoClient`.
