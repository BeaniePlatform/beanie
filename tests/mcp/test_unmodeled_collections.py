"""The tools show only the collections that have a model; `generate` is gone."""

from __future__ import annotations

import pytest

from beanie import Document
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import open_toolbox
from tests.support.database import init_on, scratch_database, server_dsn
from tests.support.mcp import assert_refused

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")


class Cup(Document):
    colour: str

    class Settings:
        name = "umm_cups"


async def test_describe_lists_only_the_modeled_collection() -> None:
    async with scratch_database("umm_describe") as database:
        await init_on(database, Cup, skip_indexes=True)
        await database["umm_cups"].insert_one({"colour": "blue"})
        await database["umm_tmp_import"].insert_one({"colour": "red"})
        async with open_toolbox(
            server_dsn(), database.name, McpConfig(), models=[Cup]
        ) as toolbox:
            page = await toolbox.call("describe", {})
            names = [entry["name"] for entry in page["collections"]]
            assert names == ["umm_cups"]
            unseen = await toolbox.call(
                "describe",
                {"topic": "collection", "collection": "umm_tmp_import"},
            )
            assert_refused(unseen)
            read = await toolbox.call(
                "query", {"collection": "umm_tmp_import"}
            )
            assert_refused(read)
            assert "red" not in str(read)


async def test_a_lookup_into_an_unmodeled_collection_is_refused_with_a_hint() -> (
    None
):
    async with scratch_database("umm_lookup") as database:
        await init_on(database, Cup, skip_indexes=True)
        await database["umm_cups"].insert_one({"colour": "blue"})
        await database["umm_tmp_import"].insert_one({"colour": "blue"})
        async with open_toolbox(
            server_dsn(), database.name, McpConfig(), models=[Cup]
        ) as toolbox:
            answer = await toolbox.call(
                "query",
                {
                    "collection": "umm_cups",
                    "pipeline": [
                        {
                            "$lookup": {
                                "from": "umm_tmp_import",
                                "localField": "colour",
                                "foreignField": "colour",
                                "as": "same",
                            }
                        }
                    ],
                },
            )
            assert_refused(answer, "umm_tmp_import")
            assert "--models" in answer["hint"]


async def test_there_is_no_generate_tool() -> None:
    async with scratch_database("umm_generate") as database:
        await init_on(database, Cup, skip_indexes=True)
        async with open_toolbox(
            server_dsn(), database.name, McpConfig(), models=[Cup]
        ) as toolbox:
            assert "generate" not in {tool.name for tool in toolbox.tools()}
