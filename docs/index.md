# Beanie

Beanie is an **Application-Aware Data Platform**. It starts with an asynchronous [Pydantic](https://docs.pydantic.dev/) ODM and extends your models directly into analytics, an admin panel, an MCP server for AI assistants, notebooks, and authentication.

## 5-minute path: ODM to Admin to MCP

Install Beanie Beta 1 (its native Rust extension [`beanie-core`](odm/native-core.md) installs automatically):

=== "pip"

    ```shell
    pip install --pre "beanie>=3.0.0b1"
    ```

=== "uv"

    ```shell
    uv add --prerelease=allow "beanie>=3.0.0b1"
    ```

=== "poetry"

    ```shell
    poetry add --allow-prereleases "beanie>=3.0.0b1"
    ```

### 1. Define a model and query it (ODM)

```python title="models.py" hl_lines="11 12 17 20"
from typing import Annotated
import asyncio

from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie.fields import Indexed


class Product(Document):
    name: str
    price: Annotated[float, Indexed()]  # (1)!


async def main():
    client = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(
        database=client.shop, document_models=[Product]
    )  # (2)!

    await Product(name="Tony's", price=5.95).insert()
    cheap = await Product.find(Product.price < 10).to_list()  # (3)!
    print(cheap)


asyncio.run(main())
```

1. `Product` is a Pydantic model and a MongoDB collection at once. `Annotated[float, Indexed()]` creates an index on `price` during `init_beanie()`.
2. `init_beanie()` connects your `Document` classes to `client.shop`, checks model rules, and ensures indexes.
3. Typed field expressions like `Product.price < 10` compile to MongoDB queries and validate operand types before sending.

### 2. Open the Admin panel on the same models

```shell title="Terminal"
pip install --pre "beanie[admin]>=3.0.0b1"
beanie admin --connection-string-env MONGODB_URI --models models
```

![Beanie Admin overview and collections list (light theme)](assets/screenshots/admin-overview-light.png#only-light)
![Beanie Admin overview and collections list (dark theme)](assets/screenshots/admin-overview-dark.png#only-dark)

### 3. Serve the same models to AI assistants (MCP)

```shell title="Terminal"
pip install --pre "beanie[mcp]>=3.0.0b1"
beanie mcp --connection-string-env MONGODB_URI --models models
```

Already have an existing MongoDB database? Run `beanie generate app --connection-string-env MONGODB_URI --mcp --auth` to generate `models.py`, `admin.py`, and a runnable FastAPI `app.py` from your live collections.

The [Quickstart](odm/quickstart.md) goes through the ODM step by step.

## Platform parts

You can use the ODM alone, or add the other parts as you need them. Every part reads the same `Document` classes.

| Part | What it does | Where to start |
|---|---|---|
| **ODM** | Maps MongoDB collections to Pydantic classes for typed CRUD, links, indexes, views, time series, encryption, migrations, and search. | [Quickstart](odm/quickstart.md) |
| **Frame & Charts** | Builds MongoDB aggregation pipelines with chained method calls (`filter`, `select`, `group_by`, `join`, `sort`), exports to Pandas/Polars/Arrow, and renders SVG/PNG charts. | [Frame](frame/index.md) |
| **Admin** | A web panel to inspect, query, edit in place, and run notebooks on your database. Started with `beanie admin` or mounted in FastAPI. | [Admin panel](batteries/admin.md) |
| **MCP server** | Serves your models and database to AI assistants and MCP clients. Read-only by default. Started with `beanie mcp`. | [MCP server](batteries/mcp.md) |
| **Notebooks** | Interactive Python notebooks backed by your Beanie models inside the admin panel (in-process or isolated container) or Jupyter. | [The notebook](batteries/admin-notebook.md), [Jupyter](batteries/jupyter.md) |
| **Auth & Access** | Pluggable authentication (sessions, JWT, OAuth/OIDC, passkeys, AWS ALB) and role-based access control shared by Admin and MCP. | [Auth](batteries/auth.md), [Roles](batteries/roles.md) |
| **CLI & Introspection** | Inspects a live MongoDB database, generates `Document` models (`beanie generate models`) or a runnable app (`beanie generate app`), and diffs schemas. | [inspect, generate and diff](odm/inspect-generate-diff.md) |
| **Batteries & Integrations** | Distributed query cache (Redis, Valkey, Memcached), MongoDB task queue, GraphQL, Click/Typer, and web framework helpers. | [Overview](batteries/index.md), [FastAPI](batteries/fastapi.md), [Starlette](batteries/starlette.md), [Litestar](batteries/litestar.md), [Flask](batteries/flask.md) |

## Requirements and optional extras

Beanie needs Python 3.11 to 3.15 and MongoDB 6.0 or newer. MongoDB 5.0 and older are not supported. Some features need a newer server, and their pages say which. For example, `describe(median=True)` of Frame, `agg.Median(approximate=True)` and `agg.Quantile` need MongoDB 7.0, and on 6.0 they raise the server's error (`describe()` without the median works on 6.0).

Optional parts have their own extras, so you install only what you use (for example `pip install --pre "beanie[admin,mcp,cache-redis]>=3.0.0b1"`):

| Extra | Adds |
|---|---|
| `beanie[admin]` | The admin panel (FastAPI, Starlette, Jinja2, Uvicorn, cryptography). |
| `beanie[admin-chat]` | AI assistant inside the admin panel (`pydantic-ai-slim`); install it together with `beanie[admin]`. |
| `beanie[mcp]` | The MCP server for AI assistants. |
| `beanie[notebook]` | Containerized notebook runner (`docker`). |
| `beanie[auth-jwt]`, `beanie[auth-oauth]`, `beanie[auth-passkeys]`, `beanie[auth-fastapi]`, `beanie[auth-starlette]`, `beanie[auth-google]`, `beanie[auth-entra]`, `beanie[auth-okta]`, `beanie[auth-keycloak]`, `beanie[auth-auth0]`, `beanie[auth-compat]` | Auth strategies, OIDC/OAuth providers, WebAuthn passkeys, framework adapters, and password hash migration. |
| `beanie[pandas]`, `beanie[polars]`, `beanie[arrow]`, `beanie[charts]` | Frame DataFrame/Arrow exports and PNG chart rendering. |
| `beanie[encryption]` | Client-Side Field Level Encryption and Queryable Encryption (`pymongo[encryption]`, `pymongocrypt`, `cryptography`). |
| `beanie[cache-redis]`, `beanie[cache-valkey]`, `beanie[cache-memcached]` | A client for the shared query cache. |
| `beanie[aws]`, `beanie[gssapi]`, `beanie[ocsp]`, `beanie[snappy]`, `beanie[zstd]` | The extras of the same names of PyMongo: AWS authentication, Kerberos (`gssapi` builds `pykerberos`, which needs the system package `libkrb5-dev` on Linux), OCSP, and snappy and zstd compression. |
| `beanie[queue]`, `beanie[auth]` | Empty: the task queue and the auth core are part of Beanie and need nothing more. |
| `beanie[ci]` | Repository CI checks (type checking and license scanning). |
| `beanie[fastapi]`, `beanie[graphql]` | FastAPI helpers and Strawberry GraphQL (`ObjectId` scalar and loader). |
| `beanie[vector]` | Embeddings for vector search. Add a provider with `vector-openai`, `vector-cohere`, `vector-voyageai`, `vector-google`, `vector-bedrock`, or `vector-sentence-transformers`. |

## License

Beanie 3 is source-available under the **Business Source License 1.1 (BSL 1.1)**, issued by Beanie Platform LLC. Non-production use is free for everyone. Production use is free for organizations that, including their affiliates, have **both** less than USD 10,000,000 in annual gross revenue and fewer than 250 employees and contractors combined. Organizations meeting or exceeding either threshold require a commercial license for production use while BSL applies, unless separately authorized. Third-party components retain their respective licenses (see `NOTICE`). The `LICENSE` accompanying each release governs. Beanie 2.x and earlier Apache-licensed releases retain their existing **Apache License 2.0** terms; Beanie 3.x, including alpha, beta and release candidate versions, is distributed under BSL 1.1. See [Licensing](project/licensing.md) for the full terms.
