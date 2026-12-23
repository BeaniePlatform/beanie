# Batteries

A battery is a part of Beanie that is not needed by every application. It lives in the same package and the same wheel, and you switch it on by installing its extra:

```shell
pip install --pre "beanie[admin]>=3.0.0b1"
```

Without the extra the battery is not loaded and its libraries are not installed. The core of Beanie (documents, queries, Frame) works the same with or without them.

## The batteries

| Battery | What it is for | Install | Page |
| --- | --- | --- | --- |
| Admin panel | A web page to look at your database, run queries, edit documents and analyse data. One command on your machine, a shared server with logins, or mounted in your site. | `beanie[admin]` | [Admin panel](admin.md) |
| MCP server | Serves one database to AI assistants (Claude, Cursor, VS Code and others) over the Model Context Protocol, with modes, rights and limits. | `beanie[mcp]` | [MCP server](mcp.md) |
| Distributed cache | The query cache shared by all processes, on Redis, Valkey or Memcached. | `beanie[cache-redis]`, `beanie[cache-valkey]`, `beanie[cache-memcached]` | [Cache](cache.md) |
| GraphQL | The `ObjectId` scalar and a loader that reads many documents by id in one query, for schemas written with Strawberry. | `beanie[graphql]` | [GraphQL](graphql.md) |
| Task queue | A queue of tasks kept in MongoDB, with priorities, dependencies, scheduled and repeating tasks, and workers. | `beanie[queue]` | [Task queue](queue.md) |
| Auth | Users, logins, sessions, tokens, roles and permissions for your application. | `beanie[auth]` | [Auth](auth.md) |
| Docker images | Small, non-root images of the admin panel and the MCP server, with a compose example and MongoDB. You build them yourself. | none | [Docker images](docker-images.md) |

Some batteries have extras of their own for optional parts: for example the admin panel has an AI assistant (`beanie[admin-chat]`), container notebooks (`beanie[notebook]`), and chart rendering (`beanie[charts]`).

## Admin panel and MCP server together

The two read the same settings file (`beanie.toml`) with the same keys, and use the same users, roles and tokens when both run in their server mode on the same database. The `[policy]` section (which collections may be seen, how many rows may be read) is one for both, so what you hide from a person in the panel is hidden from a model too.

```toml
# beanie.toml
models = ["myapp.models"]

[policy]
exclude_names = ["payments"]
```

```shell
beanie admin --config beanie.toml
beanie mcp --config beanie.toml
```

The defaults differ on purpose: `beanie admin` starts in `mode = "full"`, while `beanie mcp` starts in `read-only` locally because a language model is the one asking. Top-level `mode` in a shared `beanie.toml` applies only to `beanie admin` - `beanie mcp` ignores top-level `mode`, reads local rights from `[mcp.local]`, and reads server rights from tokens.

The `beanie` command, with all its parts and exit codes, is on [its own page](../project/commands.md).

## Guides for other frameworks and tools

These pages do not add code. They show where Beanie goes in the startup of the tool:

- Web frameworks: [FastAPI](fastapi.md), [Starlette](starlette.md), [Litestar](litestar.md), [Flask](flask.md)
- Workers and tools: [Other task queues](other-queues.md), [Jupyter notebooks](jupyter.md), [UI apps](ui-apps.md), [Click and Typer](cli.md)
