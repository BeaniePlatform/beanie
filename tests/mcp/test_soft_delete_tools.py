"""Feature tests for MCP tools interacting with soft-delete Document models."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init

pytestmark = pytest.mark.feature


class Parcel(Document):
    label: str

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def box() -> AsyncIterator[tuple[Toolbox, AsyncDatabase[Any]]]:
    async with init(
        Parcel, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        await Parcel(label="alpha").insert()
        await Parcel(label="beta").insert()
        service = DataService(
            handle.database,
            Policy(mode=Mode.FULL, allow_hard_delete=True),
            audit=MemoryAudit(),
            models={_collection_name(): Parcel},
        )
        yield Toolbox(service), handle.database


def _collection_name() -> str:
    name = Parcel.beanie_model.collection_name
    assert name is not None
    return name


def labels(answer: dict[str, Any]) -> list[str]:
    return sorted(item["label"] for item in answer["documents"])


async def delete_alpha(toolbox: Toolbox, **extra: Any) -> dict[str, Any]:
    return await toolbox.call(
        "change",
        {
            "way": "query",
            "step": "delete",
            "collection": _collection_name(),
            "filter": {"label": "alpha"},
            **extra,
        },
    )


async def test_change_delete_marks_the_document(
    box: tuple[Toolbox, AsyncDatabase[Any]],
) -> None:
    toolbox, database = box
    answer = await delete_alpha(toolbox)
    assert answer["affected"] == 1
    assert any("marked" in note for note in answer["notes"])
    row = await database[_collection_name()].find_one({"label": "alpha"})
    assert row is not None
    assert row["_deleted_at"] is not None


async def test_change_delete_hard_removes_for_good(
    box: tuple[Toolbox, AsyncDatabase[Any]],
) -> None:
    toolbox, database = box
    await delete_alpha(toolbox, hard=True)
    assert (
        await database[_collection_name()].find_one({"label": "alpha"}) is None
    )


async def test_query_leaves_deleted_documents_out(
    box: tuple[Toolbox, AsyncDatabase[Any]],
) -> None:
    toolbox, _ = box
    await delete_alpha(toolbox)
    query: dict[str, Any] = {"collection": _collection_name(), "pipeline": []}
    assert labels(await toolbox.call("query", query)) == ["beta"]
    both = await toolbox.call("query", {**query, "with_deleted": True})
    assert labels(both) == ["alpha", "beta"]
