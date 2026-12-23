"""Attack-style tests: what a token narrower than its role learns about other collections and denied names."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.mcp import McpConfig
from tests.support.database import init
from tests.support.mcp import connected, serving

pytestmark = pytest.mark.feature

mcp = pytest.importorskip("mcp")
pytest.importorskip("uvicorn")
pytest.importorskip("mcp.client.streamable_http")


class Parcel(Document):
    label: str


class Salary(Document):
    worker: str


class Parcels(Document):
    label: str


READER = AccessRole(
    name="reader",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)


def _name_of(model: type[Document]) -> str:
    name = model.beanie_model.collection_name
    assert name is not None
    return name


@pytest.fixture
async def depot() -> AsyncIterator[AsyncDatabase[Any]]:
    async with init(
        Parcel, Salary, Parcels, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        await Parcel(label="box").insert()
        await Salary(worker="ann").insert()
        await Parcels(label="crate").insert()
        yield handle.database


async def _call(
    client: Any, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    answer = json.loads(result.content[0].text)
    assert isinstance(answer, dict)
    return answer


# A reader of every collection who holds a token for one collection only.
async def test_describe_lists_only_the_collection_and_model_of_the_token(
    depot: AsyncDatabase[Any],
) -> None:
    config = McpConfig(run=RunMode.SERVER, mode=Mode.FULL)
    async with serving(
        depot,
        config,
        MemoryAudit(),
        models=[Parcel, Salary, Parcels],
    ) as (url, accounts):
        await accounts.create_role(READER)
        await accounts.create_user("ann", [READER.name])
        secret, _ = await accounts.create_token(
            "ann", "narrow", collections=(Name(_name_of(Parcel)),)
        )
        async with connected(url, secret) as client:
            answer = await _call(client, "describe", {})
            models = await _call(client, "describe", {"topic": "models"})
    assert answer["ok"] is True
    assert [c["name"] for c in answer["collections"]] == [_name_of(Parcel)]
    assert "models" not in answer
    assert [row["model"] for row in models["models"]] == ["Parcel"]
    assert "Salary" not in json.dumps(answer) + json.dumps(models)


async def test_the_policy_page_names_no_denied_collection_to_a_client(
    depot: AsyncDatabase[Any],
) -> None:
    config = McpConfig(
        run=RunMode.SERVER,
        mode=Mode.FULL,
    )
    async with serving(
        depot,
        config,
        MemoryAudit(),
        models=[Parcel, Salary, Parcels],
    ) as (url, accounts):
        await accounts.create_role(READER)
        await accounts.create_user("ann", [READER.name])
        secret, _ = await accounts.create_token("ann", "plain")
        async with connected(url, secret) as client:
            answer = await _call(client, "describe", {"topic": "policy"})
    assert answer["ok"] is True
    assert "denied_collections" not in answer
    assert "system." not in json.dumps(answer)
    assert "_beanie_admin" not in json.dumps(answer)


async def test_a_policy_page_never_names_an_excluded_collection(
    depot: AsyncDatabase[Any],
) -> None:
    config = McpConfig(
        run=RunMode.SERVER, mode=Mode.FULL, exclude_names=("secretpay",)
    )
    async with serving(
        depot,
        config,
        MemoryAudit(),
        models=[Parcel, Salary, Parcels],
    ) as (url, accounts):
        await accounts.create_role(READER)
        await accounts.create_user("ann", [READER.name])
        secret, _ = await accounts.create_token("ann", "plain")
        async with connected(url, secret) as client:
            answer = await _call(client, "describe", {"topic": "policy"})
    assert answer["ok"] is True
    assert "secretpay" not in json.dumps(answer)


async def test_an_administrator_token_limited_to_a_collection_sees_no_denied_names(
    depot: AsyncDatabase[Any],
) -> None:
    config = McpConfig(
        run=RunMode.SERVER, mode=Mode.FULL, exclude_names=("secretpay",)
    )
    async with serving(
        depot,
        config,
        MemoryAudit(),
        models=[Parcel, Salary, Parcels],
    ) as (url, accounts):
        await accounts.create_user("root", [ADMINISTRATOR.name])
        secret, _ = await accounts.create_token(
            "root", "narrow", collections=(Name(_name_of(Parcel)),)
        )
        async with connected(url, secret) as client:
            answer = await _call(client, "describe", {"topic": "policy"})
    assert answer["ok"] is True
    assert "denied_collections" not in answer
    assert "secretpay" not in json.dumps(answer)


async def test_code_naming_a_hidden_model_answers_as_an_unknown_name(
    depot: AsyncDatabase[Any],
) -> None:
    config = McpConfig(run=RunMode.SERVER, mode=Mode.FULL)
    async with serving(
        depot,
        config,
        MemoryAudit(),
        models=[Parcel, Salary, Parcels],
    ) as (url, accounts):
        await accounts.create_role(READER)
        await accounts.create_user("ann", [READER.name])
        secret, _ = await accounts.create_token(
            "ann", "narrow", collections=(Name(_name_of(Parcel)),)
        )
        async with connected(url, secret) as client:
            unknown = await _call(client, "query", {"code": "Nope.find()"})
            hidden = await _call(client, "query", {"code": "Salary.find()"})
    names = (
        "Names: Parcel, frame, col, Frame, agg, the accumulators "
        "(Sum, Count, ...) and the filter operators."
    )
    assert unknown == {
        "ok": False,
        "error": "the name 'Nope' is not allowed (line 1, column 1)",
        "hint": names,
    }
    assert hidden == {
        "ok": False,
        "error": "the name 'Salary' is not allowed (line 1, column 1)",
        "hint": names,
    }
