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

Define your MongoDB models once in Python: validation, links, `Sensitive[T]`, field encryption, soft delete, and hooks. Beanie's ODM, Admin Panel, MCP Server, Analytics, and Notebooks all run on those exact models.

## Install

```shell
pip install --pre "beanie>=3.0.0b1"
```

Requires **Python 3.11 to 3.15** and **MongoDB 6.0 or newer**. Optional extras (`beanie[admin]`, `beanie[mcp]`, `beanie[notebook]`, `beanie[auth]`, `beanie[encryption]`, cache backends) are listed in the [docs](https://docs.beanie.one/latest/#requirements-and-optional-extras).

## Quick example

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

Build the Admin Panel directly from those models (run standalone with Uvicorn or mount inside your FastAPI app):

```python
from beanie.platform.admin import AdminConfig, ModelAdmin, create_admin_app


class CustomerAdmin(ModelAdmin):
    list_display = ["email", "plan"]
    search_fields = ["plan"]


admin_app = create_admin_app(
    AdminConfig(),
    uri="mongodb://localhost:27017/app",
    models=[Customer],
    registry={Customer: CustomerAdmin},
)
```

Or launch the Admin Panel and MCP server zero-config from the CLI:

```shell
beanie admin --models app.models --connection-string mongodb://localhost:27017/app
beanie mcp   --models app.models --connection-string mongodb://localhost:27017/app
```

## What's inside

- **[ODM & Rust Core](https://docs.beanie.one/latest/odm/quickstart/)**: async Pydantic `Document` models, field encryption, soft delete, and Rust BSON/diffing (`beanie-core`).
- **[Admin Panel](https://docs.beanie.one/latest/batteries/admin/)**: model-driven CRUD, staged inline diffs, visual query explain, and RBAC.
- **[Frame & Charts](https://docs.beanie.one/latest/frame/)**: push-down MongoDB analytics to typed rows, pandas/Polars/Arrow, or SVG charts.
- **[Notebooks](https://docs.beanie.one/latest/batteries/admin-notebook/)**: interactive Python notebooks inside Admin with `.ipynb` export and container isolation.
- **[MCP Server](https://docs.beanie.one/latest/batteries/mcp/)**: scoped MongoDB access for AI assistants with `Sensitive[T]` redaction and audit logs.
- **[Auth, Migrations, Cache & Queue](https://docs.beanie.one/latest/batteries/auth/)**: OAuth/OIDC, Passkeys, MFA, zero-downtime migrations, query cache, and task queue.

## Links

- [Website & examples](https://beanie.one) | [Documentation](https://docs.beanie.one) | [Quickstart](https://docs.beanie.one/latest/odm/quickstart/)
- [Migrating from 2.x](https://docs.beanie.one/latest/project/migrating-from-2x/) | [Changelog](https://docs.beanie.one/latest/project/changelog/)
- [GitHub Discussions](https://github.com/BeaniePlatform/beanie/discussions) | [GitHub Issues](https://github.com/BeaniePlatform/beanie/issues)

## License

Beanie 3 is source-available under the [Business Source License 1.1](https://github.com/BeaniePlatform/beanie/blob/main/LICENSE) (BSL 1.1), issued by Beanie Platform LLC. Third-party components retain their respective licenses (see [NOTICE](https://github.com/BeaniePlatform/beanie/blob/main/NOTICE)). The `LICENSE` accompanying each release governs.

- Non-production use is free for everyone.
- Production use is free for organizations that, including their affiliates, have **both** less than USD 10,000,000 in annual gross revenue and fewer than 250 employees and contractors combined.
- Organizations meeting or exceeding either threshold require a commercial license for production use while BSL applies, unless separately authorized (contact `licensing@beanie.one` or visit `beanie.one`).
- Each version transitions to `GPL-2.0-or-later` on the Change Date specified in its accompanying `LICENSE` (`2029-12-22` for this version) or the fourth anniversary of its first public distribution under BSL 1.1, whichever comes first.

Beanie 2.x and earlier Apache-licensed releases retain their existing Apache License 2.0 terms. Beanie 3.x, including alpha, beta and release candidate versions, is distributed under the Business Source License 1.1, subject to applicable third-party licenses. See the [licensing page](https://docs.beanie.one/latest/project/licensing/), [NOTICE](https://github.com/BeaniePlatform/beanie/blob/main/NOTICE), and [TRADEMARKS.md](https://github.com/BeaniePlatform/beanie/blob/main/TRADEMARKS.md).
