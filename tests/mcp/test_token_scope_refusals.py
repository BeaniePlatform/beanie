"""Characterization: what a token narrower than its role is told when it asks about another collection."""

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
from tests.support.mcp import MODEL_NOTE, connected, serving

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


async def test_describe_of_a_collection_the_token_cannot_read_names_no_other(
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
            answer = await _call(
                client,
                "describe",
                {"topic": "collection", "collection": _name_of(Salary)},
            )
    assert answer == {
        "ok": False,
        "error": f"there is no collection '{_name_of(Salary)}'",
        "hint": f"Collections: {_name_of(Parcel)}" + MODEL_NOTE,
    }


async def test_a_typo_near_a_hidden_collection_never_suggests_its_name(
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
            # one letter away from "Parcels", which the token cannot read
            answer = await _call(
                client,
                "describe",
                {"topic": "collection", "collection": "Parcelz"},
            )
    assert answer["ok"] is False
    assert answer["error"] == (
        f"there is no collection 'Parcelz'; did you mean '{_name_of(Parcel)}'?"
    )
    assert answer["hint"] == f"Collections: {_name_of(Parcel)}" + MODEL_NOTE
    assert _name_of(Parcels) not in json.dumps(answer)


async def test_an_unscoped_administrator_token_sees_no_denied_collections(
    depot: AsyncDatabase[Any],
) -> None:
    config = McpConfig(run=RunMode.SERVER, mode=Mode.FULL)
    async with serving(
        depot,
        config,
        MemoryAudit(),
        models=[Parcel, Salary, Parcels],
    ) as (url, accounts):
        await accounts.create_user("root", [ADMINISTRATOR.name])
        secret, _ = await accounts.create_token("root", "all")
        async with connected(url, secret) as client:
            answer = await _call(client, "describe", {"topic": "policy"})
    assert answer["ok"] is True
    assert "denied_collections" not in answer
    assert "system." not in json.dumps(answer)


async def test_a_closed_collection_and_a_missing_one_are_refused_alike(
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
            closed = await _call(
                client, "query", {"collection": _name_of(Salary)}
            )
            missing = await _call(client, "query", {"collection": "Nothing"})
    assert closed == {
        "ok": False,
        "error": f"the collection '{_name_of(Salary)}' is not available "
        "under this policy",
        "hint": "List the collections to see which ones can be used.",
    }
    assert missing["error"] == closed["error"].replace(
        _name_of(Salary), "Nothing"
    )
    assert missing["hint"] == closed["hint"]
