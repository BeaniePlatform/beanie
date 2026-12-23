"""A `pivot` whose columns clash is refused wherever its stages run, not only
in `Frame.to_list()`: `Frame.explain()` that runs the pipeline, and the tools
of the MCP server (a saved or written pipeline and code as text), which run through the data service. What such a
caller gets is the text and the hint of the pivot; nothing is written."""

from collections.abc import AsyncIterator
from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Right,
    RunMode,
)
from beanie.platform.mcp import McpConfig, open_session
from tests.support.database import init, server_dsn

pytestmark = pytest.mark.feature

HINT = "Rename the index column or filter the clashing value out of `on`."
CLASHING = (("a", "(none)"), ("a", None), ("b", "y"))


class Reading(Document):
    text: str
    tag: str | int | None = None


@pytest.fixture
async def database():
    async with init(Reading) as database:
        yield database


@pytest.fixture
async def assistant(database) -> AsyncIterator[Any]:
    """The tools of a local MCP server that may read `Reading`."""
    role = AccessRole(
        name="pivot-reader",
        mode=Mode.FULL,
        collections=Collections.SELECTED,
        select=(Name("Reading"),),
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
        },
    )
    config = McpConfig(run=RunMode.LOCAL, mode=Mode.FULL, local_role=role)
    async with open_session(
        server_dsn(), database.name, config, models=[Reading]
    ) as session:
        yield session.local_toolbox(auth="stdio")


def pivoted():
    return Reading.find().frame().pivot(index="text", on="tag")


async def insert_readings(*tags):
    for text, tag in tags:
        await Reading(text=text, tag=tag).insert()


def refused(answer):
    assert answer["ok"] is False
    assert "the text '(none)'" in answer["error"]
    assert answer["hint"] == HINT


async def test_a_pivot_without_a_clash_runs_through_the_query_tool(
    database, assistant
):
    await insert_readings(("a", "x"), ("b", "y"))
    answer = await assistant.call(
        "query",
        {
            "collection": "Reading",
            "pipeline": pivoted().get_aggregation_pipeline(),
        },
    )
    assert answer["documents"] == [
        {"text": "a", "x": 1},
        {"text": "b", "y": 1},
    ]


async def test_a_filter_before_the_pivot_stays_in_the_pipeline_of_the_query_tool(
    database, assistant
):
    await insert_readings(("a", "x"), ("b", "y"))
    answer = await assistant.call(
        "query",
        {
            "collection": "Reading",
            "pipeline": pivoted()
            .filter(Reading.text == "a")
            .get_aggregation_pipeline(),
        },
    )
    assert answer["documents"] == [{"text": "a", "x": 1}]


async def test_the_plan_of_a_clashing_pivot_is_still_given(database):
    await insert_readings(*CLASHING)
    plan = await pivoted().explain()
    assert plan["ok"] == 1.0
    assert len(plan["stages"]) >= 4


async def test_explain_that_runs_the_pipeline_refuses_a_clashing_pivot(
    database,
):
    await insert_readings(*CLASHING)
    with pytest.raises(QueryError) as caught:
        await pivoted().explain("executionStats")
    assert "the text '(none)'" in str(caught.value)
    assert caught.value.beanie_hint == HINT


async def test_the_query_tool_refuses_a_clashing_pivot_of_a_pipeline(
    database, assistant
):
    await insert_readings(*CLASHING)
    refused(
        await assistant.call(
            "query",
            {
                "collection": "Reading",
                "pipeline": pivoted().get_aggregation_pipeline(),
            },
        )
    )


async def test_the_query_tool_refuses_a_clashing_pivot_written_as_code(
    database, assistant
):
    await insert_readings(*CLASHING)
    refused(
        await assistant.call(
            "query",
            {"code": 'Reading.find().frame().pivot(index="text", on="tag")'},
        )
    )
