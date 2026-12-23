# MCP server

`beanie mcp` serves one MongoDB database to MCP clients: AI assistants and tools that speak the Model Context Protocol (Claude, Cursor, VS Code and others). The client can look at the collections, read data with an aggregation pipeline, keep named queries, and, if you allow it, change documents. Every request goes through a gate that checks the mode, the collections the role may see, and the limits.

`beanie mcp` works on the Beanie models you pass with `--models` (or `models` in `beanie.toml`), and only on them. If your database does not have models yet, scaffold them once with `beanie generate models` or `beanie generate app` (see [Your models](admin-models.md#from-a-database-without-models-to-models-beanie-generate)).

## Installation

```shell
pip install --pre "beanie[mcp]>=3.0.0b1"
```

## Quick start: on your machine

=== "Python"

    ```python
    import asyncio

    from pymongo import AsyncMongoClient

    from beanie import Document, init_beanie
    from beanie.platform.mcp import McpConfig, open_session


    class Customer(Document):
        name: str
        email: str


    class Order(Document):
        customer_name: str
        total: float


    async def main() -> None:
        uri = "mongodb://localhost:27017/shop"
        client: AsyncMongoClient[dict[str, object]] = AsyncMongoClient(uri)
        await init_beanie(
            database=client["shop"],
            document_models=[Customer, Order],
        )

        config = McpConfig(max_limit=200)
        async with open_session(
            uri, "shop", config, models=[Customer, Order]
        ) as session:
            toolbox = session.local_toolbox()
            catalog = await toolbox.call("describe", {"topic": "database"})
            print(catalog)


    asyncio.run(main())
    ```

=== "CLI"

    ```shell
    beanie mcp --connection-string mongodb://localhost:27017/shop --models myapp.models
    ```

=== "beanie.toml"

    ```toml title="beanie.toml"
    models = ["myapp.models"]  # (1)!

    [mcp]
    transport = "stdio"

    [mcp.local]
    mode = "read-only"  # (2)!
    collections = "all"
    ```

    1. Required: collections without a model are hidden.
    2. Local MCP defaults to `read-only` (View and Query only).

    ```shell
    beanie mcp --connection-string-env BEANIE_URI --database shop --config beanie.toml
    ```


=== "No Beanie yet (beanie generate app)"

    Scaffold `models.py`, `admin.py`, and a runnable FastAPI `app.py` with
    MCP wired up directly from an existing MongoDB database:

    ```shell
    beanie generate app \
      --connection-string-env BEANIE_URI \
      --database shop --all --out ./shop_app --mcp
    ```

    Then point `beanie mcp` at the generated models module:

    ```shell
    beanie mcp --database shop --models shop_app.models
    ```

The server talks to the client over standard input and output (stdio). You do not start it yourself: the client starts it. In the client's settings you give the command:

=== "Claude Desktop"

    ```json title="claude_desktop_config.json"
    {
      "mcpServers": {
        "shop": {
          "command": "beanie",
          "args": ["mcp", "--database", "shop", "--models", "myapp.models"],
          "env": {"BEANIE_URI": "mongodb://localhost:27017"}
        }
      }
    }
    ```

=== "Cursor"

    ```json title=".cursor/mcp.json"
    {
      "mcpServers": {
        "shop": {
          "command": "beanie",
          "args": ["mcp", "--database", "shop", "--models", "myapp.models"],
          "env": {"BEANIE_URI": "mongodb://localhost:27017"}
        }
      }
    }
    ```

=== "VS Code"

    ```json title=".vscode/mcp.json"
    {
      "servers": {
        "shop": {
          "type": "stdio",
          "command": "beanie",
          "args": ["mcp", "--database", "shop", "--models", "myapp.models"],
          "env": {"BEANIE_URI": "mongodb://localhost:27017"}
        }
      }
    }
    ```

The connection string can be given three ways, so it does not have to show in a process list: `--connection-string-env NAME` (the name of an environment variable, `BEANIE_URI` by default), `--connection-string-file PATH` (a file with the string), or `--connection-string` itself. `--database` names the database when the string does not.

This is the **local mode**: one person at their own machine, no login, nothing is kept in the database. Start the server on HTTP instead of stdio with `--transport http`. It then listens on `127.0.0.1:8765` and the address for the client is `http://127.0.0.1:8765/mcp`. The local mode refuses a host that is not loopback, because anyone who could reach it would use your database. For a network address use [server mode](mcp-server.md#server-mode-a-shared-deployment).

## What the client gets

| Tool | What it does |
| --- | --- |
| `describe` | Lists the collections (a collection on which the client holds rights but not View is listed with `documents: null`), shows the fields of one, explains how to write a query (topic `query`) and lists every step and function of the code form (topic `code`, one page, built from the code reader itself) and shows the models as they are written in code (topic `models`). The client starts here. In the code form a model that is named like an aggregation (a `Count` of your own) is the model there, calling it is refused, and the aggregation is written `agg.Count()`. |
| `query` | Reads data. The default is a MongoDB aggregation pipeline, for example `{"collection": "orders", "pipeline": [...]}`. Beanie or Frame code in `code` is one more way, as text that is read and never run, for example `frame("orders").explode("items").group_by(sku="items.sku").agg(units=Sum("items.qty"))`, or with a model that `describe` lists. The answer says whether it is exact, sampled or cut short, and shows the pipeline that ran (and the Frame code for it, under `python`). |
| `saved` | Keeps, lists, shows and deletes named queries. A saved query runs through `query`. |
| `change` | Inserts, changes, deletes or restores documents, in one of two ways (`way`: `query` or `object`) and a `step` of that way, see [How a change is written](mcp-tools.md#how-a-change-is-written). It exists only when the rights of the client allow a change (Add, Change or Delete). Its steps are the ones the rights of the client allow: a token that holds only Add sees only `insert`. `$out` and `$merge` are refused everywhere: store a result with your application code. |

The server also offers the collections, saved queries and recipes as resources (`beanie://collection/NAME`, `beanie://saved/NAME`, `beanie://recipe/NAME`; the name is percent-encoded, so `my coll` is `beanie://collection/my%20coll`) and two kinds of prompts: `explore` (get to know a collection) and one prompt per recipe. When the description of the database is refused, the list of resources is an error that carries the text and the hint of the refusal, not an empty list; the list still counts as a call of `describe` in the audit.

The arguments of a tool are checked before anything runs. A flag such as `dry_run` or `with_deleted` must be `true` or `false`: the text `"false"`, `0` and `1` are refused, because a text is true for most code. A number such as `expected_count` must be a whole number, and a name such as `collection`, `recipe`, `saved` or `code` must be text: a list or a number is refused with "'recipe' must be text". An argument name the tool does not have is refused, and the answer names the closest one (`dry-run` gives "did you mean `dry_run`"). A `null` reads as "not given", like a missing argument. 

A query asked by a recipe (`recipe` and `args` of the `query` tool) answers with the Frame code of the recipe in `python` (for example `frame("orders").top(value="status", n=5)`), which is the same text `code` accepts. The `histogram` recipe returns one row per bucket with `bucket_min`, `bucket_max`, and `count`.


For full details on query shapes, Frame code limits, recipes, query cost, saved queries, soft delete, and writes, see [Queries, Writes & Saved Queries](mcp-tools.md).

## Several databases

One server serves exactly one database. For two databases, start two servers, each with its own `--database` and its own policy, and register them as separate MCP servers in the client:

```json
{
  "mcpServers": {
    "shop": {
      "command": "beanie",
      "args": ["mcp", "--database", "shop", "--config", "shop.toml"],
      "env": {"BEANIE_URI": "mongodb://localhost:27017"}
    },
    "analytics": {
      "command": "beanie",
      "args": ["mcp", "--database", "analytics", "--models", "analytics.models"],
      "env": {"BEANIE_URI": "mongodb://localhost:27017"}
    }
  }
}
```

A query across databases is not possible, and this is on purpose: each server has one set of rules, so a query can never mix data under different rules. A pipeline that points at another database is refused.

## Good to know

- **It looks before it changes.** Nothing is written to your database by reading. In the local mode nothing is written at all, so saved queries live in memory until the server stops. The service collection appears in the server mode, when the first user, role, token or saved query is stored, and there saved queries are shared by all clients.
- **Queries are pipelines.** There is no query language of our own. JavaScript (`$where`, `$function`, `$accumulator`) is always refused. So are the stages that show the server and not your data (`$collStats`, `$indexStats`, `$currentOp` and the like): "the stage '$collStats' is administrative and never allowed". The panel reads the use of indexes by its own call, never through a pipeline of a client.
- **Answers are small on purpose.** Long results are cut at the limit and say so, so a model does not fill its window with rows.
- **A model can be wrong.** When a client may change data, a change is checked by its rights, the database user and `max_scan_docs`, and a dry run shows the cost first. Start with the rights to read (View and Query), and give more only when you want the model to change data.
- **Audit.** Every request is written as one JSON line on the standard error output (it names the user in the server mode). Standard output is left for the protocol. Send the lines where you keep your logs. The audit event keeps a short text for an error (the kind of error and its code, for example `the database refused the request (DuplicateKeyError, code 11000)`), never the text of the driver, which can name a value; the request in the event holds names and shape, never the values (a value is written as `...`). It is still a record of what people did, so treat the place where the audit lines go (the log, or the store of your own sink) with care: limit who can read it and how long it is kept.
- **Stopping.** Ctrl+C stops the server. A client that was connected can connect again.


## Where to read next

| You want to | Page |
| --- | --- |
| Run queries (MQL, Frame code, recipes), manage saved queries, inspect models, and write changes safely | [Queries, Writes & Saved Queries](mcp-tools.md) |
| Configure rights, `[policy]` limits, audit journal retention, `beanie.toml`, and HTTP server mode with users and tokens | [Server Mode, Roles & Config](mcp-server.md) |

Your project directory must be importable when passing `--models` (see [Your project must be importable](admin.md#your-project-must-be-importable)).
