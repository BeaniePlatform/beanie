<p align="center">
  <a href="https://beanie.one">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/BeaniePlatform/beanie/main/assets/logo/beanie-logo-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/BeaniePlatform/beanie/main/assets/logo/beanie-logo-light.svg">
      <img alt="Beanie" src="https://raw.githubusercontent.com/BeaniePlatform/beanie/main/assets/logo/beanie-logo-light.svg" width="320">
    </picture>
  </a>
</p>

<p align="center">
  <strong>Application-Aware Data Platform</strong>
</p>

[![PyPI version](https://img.shields.io/pypi/v/beanie.svg)](https://pypi.org/project/beanie/)
[![License: BSL 1.1](https://img.shields.io/badge/License-BSL%201.1-blue.svg)](https://github.com/BeaniePlatform/beanie/blob/main/LICENSE)
[![Documentation](https://img.shields.io/badge/docs-docs.beanie.one-blue)](https://docs.beanie.one)
[![Website](https://img.shields.io/badge/web-beanie.one-dc2626)](https://beanie.one)

---

Most database tools treat MongoDB collections as raw, untyped JSON. **Beanie** is an application-aware data platform: you define your models, validation, links, `Sensitive[T]` rules, client-side encryption, soft delete, and write hooks once in Python. Every tool in Beanie reads and enforces those exact definitions.

## What is included

| Component | What it does |
| :--- | :--- |
| **ODM & Rust Core** | Typed Pydantic `Document` models, `Annotated` indexes, `Link` / `BackLink` relations, `Sensitive[T]`, field-level `Encrypted` ciphers, soft delete, revisions, and `beanie-core` (Rust PyO3) for BSON encoding and state diffing. |
| **Admin Panel** | Built directly from your models: browse & nested inline editing with staged diffs, `Query` (`Find`, `Aggregate`, and transactional Pydantic-validated `Update` with Visual Explain), schema & index inspection, and role-based access. |
| **Frame & Charts** | Write filter, join, group, and window pipelines in Python; MongoDB executes them where the data lives, returning typed rows, pandas/Polars/Arrow tables, or SVG charts (`bar`, `barh`, `line`, `area`, `scatter`, `histogram`, `heatmap`). |
| **Notebooks** | Python notebooks inside the Admin Panel with your models, `Frame`, `agg`, and `chart` ready in every cell, plus `.ipynb` export and isolated container execution for server deployments. |
| **MCP Server** | Scoped MongoDB access for AI assistants (`describe(topic="models")`, query guardrails, `Sensitive[T]` exclusions, and audit logging) sharing the same policy engine as the Admin Panel. |
| **Auth, Migrations, Cache & Queue** | Passwords, ES256 JWTs, OAuth/OIDC, Passkeys, TOTP MFA, RBAC; zero-downtime migrations with atomic MongoDB lease; query cache with automatic write invalidation; and a MongoDB-backed task queue. |

## Install

```shell
pip install --pre "beanie>=3.0.0b1"
```

Requires **Python 3.11 to 3.15** and **MongoDB 6.0 or newer**.

Optional extras (such as `beanie[admin]`, `beanie[mcp]`, `beanie[notebook]`, `beanie[auth]`, `beanie[encryption]`, `beanie[cache-redis]`, `beanie[cache-valkey]`, `beanie[cache-memcached]`) are listed in the [documentation](https://docs.beanie.one/latest/#requirements-and-optional-extras).

## Quick example

Define your `Document` once in Python:

```python
import asyncio
from typing import Annotated

from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie.fields import AesSiv, Encrypted, Indexed, Keys, Sensitive


class Customer(Document):
    email: Annotated[Sensitive[str], Indexed(unique=True)]
    tax_id: Annotated[str, Encrypted(AesSiv())]
    plan: str = "starter"

    class Settings:
        name = "customers"
        use_soft_delete = True
        use_state_management = True


async def main() -> None:
    client = AsyncMongoClient("mongodb://localhost:27017")
    keys = Keys(root=Sensitive(b"replace-with-32-byte-secret-key!"))
    await init_beanie(database=client.app, document_models=[Customer], keys=keys)

    customer = Customer(
        email=Sensitive("elena@example.com"),
        tax_id="US-94-3829104",
        plan="enterprise",
    )
    await customer.insert()

    # Minimal $set diff powered by state tracking
    customer.plan = "growth"
    await customer.save_changes()

    # Soft delete marks _deleted_at instead of removing the row
    await customer.delete()


asyncio.run(main())
```

Point the Admin Panel or MCP server at the same models:

```shell
beanie admin --models app.models --connection-string mongodb://localhost:27017/app
beanie mcp   --models app.models --connection-string mongodb://localhost:27017/app
```

See the [quickstart](https://docs.beanie.one/latest/odm/quickstart/) and [Migrating from 2.x](https://docs.beanie.one/latest/project/migrating-from-2x/) for full setup details.

## Where to go next

- [Website & real-world examples](https://beanie.one)
- [Documentation](https://docs.beanie.one)
- [Migrating from 2.x](https://docs.beanie.one/latest/project/migrating-from-2x/)
- [Changelog](https://docs.beanie.one/latest/project/changelog/)
- [GitHub Discussions](https://github.com/BeaniePlatform/beanie/discussions) - questions, ideas, and Beta 1 feedback
- [GitHub Issues](https://github.com/BeaniePlatform/beanie/issues) - bug reports

## License

Beanie 3 (code, documentation, and tests) is released 100% under the [Business Source License 1.1](https://github.com/BeaniePlatform/beanie/blob/main/LICENSE) by Beanie Platform LLC. The source is public. Non-production use is free for everyone, and production use is free for organizations (including affiliates) with less than USD 10,000,000 in annual gross revenue and fewer than 250 employees and contractors. Larger organizations require a commercial license (see `beanie.one` or contact `licensing@beanie.one`). Each version converts to `GPL-2.0-or-later` on the Change Date stated in `LICENSE` (`2029-12-22` for this version) or the fourth anniversary of its first public distribution, whichever comes first. See the [licensing page](https://docs.beanie.one/latest/project/licensing/) for details.

Versions of Beanie before 3.0 stay under the Apache License 2.0. See [NOTICE](https://github.com/BeaniePlatform/beanie/blob/main/NOTICE).
