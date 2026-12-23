"""Unit tests confirming MQL pipelines are the default query form and Beanie/Frame code is an alternative."""

from collections.abc import AsyncIterator
from typing import Any

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._code import read_code
from beanie.platform.mcp._code_help import code_page, code_summary
from beanie.platform.mcp._server import INSTRUCTIONS
from beanie.platform.mcp._toolbox import QUERY_PROPERTIES, Tool, Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.unit

OLD_WORDS = (
    "only when the Beanie stack",
    "Use 'code' only",
    "it is the first form and the safer one",
    "main language",
    "low level",
)


class Order(Document):
    plan: str
    amount: int

    class Settings:
        name = "orders"


@pytest.fixture
async def box() -> AsyncIterator[Toolbox]:
    async with scratch_database("mcp_mql_default") as database:
        await init_on(database, Order, skip_indexes=True)
        await database["orders"].insert_many(
            [{"plan": "pro", "amount": 10}, {"plan": "free", "amount": 5}]
        )
        service = DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            audit=MemoryAudit(),
            models={"orders": Order},
        )
        yield Toolbox(service)


def query_tool(box: Toolbox) -> Tool:
    return next(t for t in box.tools() if t.name == "query")


# -- the text of the tool ---------------------------------------------------------------


def test_the_tool_text_leads_with_the_pipeline_and_code_is_one_more_way(
    box: Toolbox,
) -> None:
    text = query_tool(box).description
    assert text.index("pipeline") < text.index("Beanie")
    assert text.index("'collection'") < text.index("'code'")
    assert "one more way" in text
    assert "describe topic 'code'" in text


def test_the_tool_text_has_none_of_the_old_words(box: Toolbox) -> None:
    text = query_tool(box).description
    for words in OLD_WORDS:
        assert words not in text


def test_the_collection_and_the_pipeline_are_the_first_fields(
    box: Toolbox,
) -> None:
    properties: dict[str, Any] = query_tool(box).schema["properties"]
    assert list(properties)[:3] == ["collection", "pipeline", "code"]
    assert list(properties) == list(QUERY_PROPERTIES) + [
        k for k in properties if k not in QUERY_PROPERTIES
    ]


def test_the_fields_are_the_same_as_before(box: Toolbox) -> None:
    properties: dict[str, Any] = query_tool(box).schema["properties"]
    for name in (
        "collection",
        "pipeline",
        "code",
        "limit",
        "show",
        "recipe",
        "args",
        "saved",
        "plan_only",
    ):
        assert name in properties, name


def test_the_example_of_the_code_field_is_read_by_the_reader(
    box: Toolbox,
) -> None:
    description = query_tool(box).schema["properties"]["code"]["description"]
    assert "one more way" in description
    example = description[description.index("frame(") :]
    assert read_code(example).pipeline


def test_no_field_calls_the_pipeline_the_low_level_path(
    box: Toolbox,
) -> None:
    for name, spec in query_tool(box).schema["properties"].items():
        assert "low level" not in spec.get("description", ""), name
        assert "main language" not in spec.get("description", ""), name


# -- the instructions of the server -------------------------------------------------------


def test_the_instructions_say_the_pipeline_first() -> None:
    text = INSTRUCTIONS
    assert text.index("pipeline") < text.index("Beanie")
    assert "one more way" in text
    for words in OLD_WORDS:
        assert words not in text


# -- the help --------------------------------------------------------------------------


def test_the_code_page_says_code_is_one_more_way() -> None:
    what = code_page()["what"]
    assert "one more way" in what
    for words in OLD_WORDS:
        assert words not in what
    assert code_summary()["what"] == what


async def test_the_query_topic_leads_with_the_language(box: Toolbox) -> None:
    result = await box.call("describe", {"topic": "query"})
    first = next(key for key in result if key != "ok")
    assert first == "language"
    language = result["language"]
    assert language.index("pipeline") < language.index("Beanie")
    assert "one more way" in language
    assert "low level" not in language
    assert "pipeline" in result["shape"]


# -- execution -------------------------------------------------------------------------


async def test_a_pipeline_still_works(box: Toolbox) -> None:
    answer = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$group": {"_id": "$plan", "n": {"$sum": 1}}}],
        },
    )
    assert answer["ok"] is True
    assert len(answer["documents"]) == 2


async def test_code_still_works(box: Toolbox) -> None:
    answer = await box.call(
        "query", {"code": 'frame("orders").filter({"plan": "pro"}).count()'}
    )
    assert answer["ok"] is True
    assert answer["documents"] == [{"count": 1}]
