"""Feature tests for MCP role collection modes, exclusions, and ignored rights (Export, History)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.fields import Sensitive
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init
from tests.support.mcp import connected, serving

pytestmark = pytest.mark.feature

mcp = pytest.importorskip("mcp")
pytest.importorskip("uvicorn")
server_module = pytest.importorskip("beanie.platform.mcp._server")
pytest.importorskip("mcp.client.streamable_http")


class Product(Document):
    name: str


class Person(Document):
    pin: Sensitive[str]


def _collection_name(model: type[Document]) -> str:
    name = model.beanie_model.collection_name
    assert name is not None
    return name


@pytest.fixture
async def catalog() -> AsyncIterator[AsyncDatabase[Any]]:
    async with init(
        Product, Person, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        await Product(name="mug").insert()
        await Person(pin=Sensitive("1234")).insert()
        yield handle.database


async def test_non_sensitive_role_reaches_product_but_hides_person(
    catalog: AsyncDatabase[Any],
) -> None:
    prod = _collection_name(Product)
    pers = _collection_name(Person)
    role = AccessRole(
        name="ns-reader",
        mode=Mode.READ_ONLY,
        collections=Collections.NON_SENSITIVE,
        rights={Right.READ, Right.QUERY},
    )
    config = McpConfig(run=RunMode.SERVER, mode=Mode.FULL)
    async with serving(
        catalog, config, MemoryAudit(), models=[Product, Person]
    ) as (url, accounts):
        await accounts.create_role(role)
        await accounts.create_user("ann", [role.name])
        secret, _ = await accounts.create_token("ann", "laptop")
        async with connected(url, secret) as client:
            ok = await client.call_tool("query", {"collection": prod})
            assert '"ok": true' in ok.content[0].text.lower()
            denied = await client.call_tool("query", {"collection": pers})
            assert '"ok": false' in denied.content[0].text.lower()


async def test_exclusions_and_export_history_rights_in_mcp_toolbox(
    catalog: AsyncDatabase[Any],
) -> None:
    prod = _collection_name(Product)
    pers = _collection_name(Person)
    role = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=(Name(pers),),
        rights={Right.READ, Right.QUERY, Right.EXPORT, Right.HISTORY},
    )
    person = effective([role])
    policy = Policy(mode=Mode.FULL, person=person)
    box = Toolbox(
        DataService(
            catalog,
            policy,
            models={prod: Product, pers: Person},
        )
    )
    assert (await box.call("query", {"collection": prod}))["ok"] is True
    assert (await box.call("query", {"collection": pers}))["ok"] is False
