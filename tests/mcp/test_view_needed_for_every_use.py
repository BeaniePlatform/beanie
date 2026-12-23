"""A query on a collection needs the view of it, whatever else the grant holds
(a write needs it too: see test_write_needs_view)."""

from __future__ import annotations

from typing import Any

import pytest

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")


class Cup(Document):
    colour: str

    class Settings:
        name = "vn_cups"


async def _refused(grant: str, tool: str, arguments: dict[str, Any]) -> None:
    async with scratch_database("vn_cups_db") as database:
        await init_on(database, Cup, skip_indexes=True)
        await database["vn_cups"].insert_many(
            [{"colour": "blue"}, {"colour": "red"}]
        )
        answer = await LocalAssistant(database, grant, models=[Cup]).call(
            tool, arguments
        )
        assert_refused(answer, "view")
        assert await database["vn_cups"].count_documents({}) == 2
        assert (
            await database["vn_cups"].count_documents({"colour": "blue"}) == 1
        )


QUERY = (
    "query",
    {"collection": "vn_cups", "pipeline": [{"$match": {"colour": "blue"}}]},
)


async def test_a_query_right_without_the_view_is_refused() -> None:
    await _refused("vn_cups:query", *QUERY)


async def test_a_query_with_a_change_right_and_no_view_is_refused() -> None:
    await _refused("vn_cups:query,change", *QUERY)


async def test_an_unmodeled_and_a_missing_name_get_the_same_answer() -> None:
    async with scratch_database("vn_same") as database:
        await init_on(database, Cup, skip_indexes=True)
        await database["vn_other"].insert_one({"colour": "red"})
        box = LocalAssistant(database, "*:view,query", models=[Cup])
        answers = []
        for name in ("vn_other", "vn_missing"):
            answers.append(
                await box.call(
                    "describe", {"topic": "collection", "collection": name}
                )
            )
        for answer in answers:
            assert_refused(answer)
            assert "--models" in answer["hint"]
            assert "beanie generate models" in answer["hint"]
        first, second = (
            {
                key: str(value).replace(name, "X")
                for key, value in answer.items()
            }
            for answer, name in zip(answers, ("vn_other", "vn_missing"))
        )
        assert first == second
