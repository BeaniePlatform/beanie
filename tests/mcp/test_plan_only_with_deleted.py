"""plan_only counts the rows marked by a soft delete only with with_deleted."""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init

pytestmark = pytest.mark.feature


class Crate(Document):
    label: str

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def crates() -> AsyncIterator[Toolbox]:
    async with init(
        Crate, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        for number in range(5):
            await Crate(label=f"c{number}").insert()
        await Crate.find({"label": {"$in": ["c0", "c1", "c2"]}}).delete()
        name = Crate.beanie_model.collection_name
        assert name is not None
        service = DataService(
            handle.database,
            Policy(mode=Mode.READ_ONLY),
            audit=MemoryAudit(),
            models={name: Crate},
        )
        yield Toolbox(service)


def _name() -> str:
    name = Crate.beanie_model.collection_name
    assert name is not None
    return name


async def _planned(box: Toolbox, **extra: Any) -> dict[str, Any]:
    return await box.call(
        "query",
        {"collection": _name(), "pipeline": [], "plan_only": True, **extra},
    )


async def test_the_estimate_counts_the_live_rows_only_by_default(
    crates: Toolbox,
) -> None:
    planned = await _planned(crates)
    assert planned["ok"] is True
    assert planned["cost"]["documents"] == 2


async def test_the_estimate_counts_every_row_with_with_deleted(
    crates: Toolbox,
) -> None:
    planned = await _planned(crates, with_deleted=True)
    assert planned["ok"] is True
    assert planned["cost"]["documents"] == 5


async def test_the_cost_of_a_run_agrees_with_the_plan(crates: Toolbox) -> None:
    ran = await crates.call(
        "query", {"collection": _name(), "pipeline": [], "with_deleted": True}
    )
    assert ran["cost"]["documents"] == 5


async def test_the_runner_counts_the_live_rows_unless_told_otherwise(
    crates: Toolbox,
) -> None:
    query = {"collection": _name(), "pipeline": []}
    live = await crates.runner.plan(query)
    wide = await crates.runner.plan(query, with_deleted=True)
    assert live.cost is not None
    assert wide.cost is not None
    assert (live.cost.documents, wide.cost.documents) == (2, 5)


async def test_the_server_plan_leaves_out_the_marked_rows_only_when_asked(
    crates: Toolbox,
) -> None:
    live = await crates.service.explain(_name(), [])
    wide = await crates.service.explain(_name(), [], with_deleted=True)
    assert "_deleted_at" in json.dumps(live.plan, default=str)
    assert "_deleted_at" not in json.dumps(wide.plan, default=str)


async def test_the_estimated_count_leaves_out_the_marked_rows_unless_asked(
    crates: Toolbox,
) -> None:
    assert await crates.service.estimated_count(_name()) == 2
    assert (
        await crates.service.estimated_count(_name(), with_deleted=True) == 5
    )
