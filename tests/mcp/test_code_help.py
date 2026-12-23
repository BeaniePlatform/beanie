"""Unit tests for the `code` help page returned by `describe(topic='code')`."""

from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._code import read_code, vocabulary
from beanie.platform.mcp._code_help import code_page, code_summary
from beanie.platform.mcp._server import INSTRUCTIONS
from beanie.platform.mcp._toolbox import Toolbox
from beanie.platform.mcp._vocabulary import TOPICS
from tests.support.database import scratch_database

pytestmark = pytest.mark.unit

pytest.importorskip("mcp")


def _toolbox(db: AsyncDatabase[Any]) -> Toolbox:
    service = DataService(
        db, Policy(mode=Mode.READ_ONLY), audit=MemoryAudit(), models={}
    )
    return Toolbox(service)


def _listed(page: dict[str, Any], key: str) -> list[str]:
    return [name for group in page["groups"] for name in group[key]]


def test_every_reader_step_is_on_the_page() -> None:
    page = code_page()
    assert sorted(_listed(page, "steps")) == sorted(vocabulary().steps)


def test_every_reader_function_and_operator_is_on_the_page() -> None:
    page = code_page()
    assert sorted(page["functions"]) == sorted(vocabulary().functions)
    assert sorted(page["operators"]) == sorted(vocabulary().operators)


def test_code_page_fits_in_compact_line_budget() -> None:
    page = code_page()
    lines = [
        line
        for group in page["groups"]
        for line in (group["name"], *group["examples"])
    ]
    assert len(lines) <= 40


def test_every_example_is_accepted_by_reader() -> None:
    page = code_page()
    examples = [e for group in page["groups"] for e in group["examples"]]
    assert len(examples) >= 8
    for source in examples:
        read_code(source)


def test_every_step_has_frame_signature() -> None:
    page = code_page()
    assert sorted(page["signatures"]) == sorted(vocabulary().steps)
    assert page["signatures"]["join"] == (
        "join(other, *, left_on, right_on='_id', how='inner', as_=None, with_deleted=False)"
    )
    assert page["signatures"]["count"] == "count(name='count')"
    assert page["signatures"]["group_by"] == "group_by(*fields, **named)"


def test_common_mistakes_cover_expected_topics() -> None:
    mistakes = " ".join(code_page()["mistakes"])
    for word in (
        "explode",
        "Count()",
        "group_by",
        "bucket",
        "left",
        "CountIf",
        "Quarter",
        "group_by().agg",
        "agg.Size",
    ):
        assert word in mistakes, word


def test_agg_after_group_by_advice_is_given_once() -> None:
    advice = [
        m for m in code_page()["mistakes"] if "comes after group_by" in m
    ]
    assert len(advice) == 1
    assert "Totals over all rows are group_by().agg(...)" in advice[0]


def test_summary_examples_come_from_the_group_and_window_groups() -> None:
    page = code_page()
    by_name = {group["name"]: group["examples"] for group in page["groups"]}
    summary = code_summary()
    assert summary["example"] == by_name["group"][0]
    assert summary["windows_example"] == by_name["window"][0]


def test_no_example_leaves_an_object_repr_in_pipeline() -> None:
    page = code_page()
    for group in page["groups"]:
        for source in group["examples"]:
            assert "object at" not in str(read_code(source).pipeline), source


def test_every_group_has_at_least_one_example() -> None:
    for group in code_page()["groups"]:
        assert group["examples"], group["name"]


@pytest.mark.parametrize("name", ["code", "query"])
def test_code_and_query_topics_are_listed(name: str) -> None:
    assert name in [topic.name for topic in TOPICS]


async def test_describe_topic_code_returns_code_page() -> None:
    async with scratch_database("mcp_help") as db:
        result = await _toolbox(db).call("describe", {"topic": "code"})
    assert result["groups"] == code_page()["groups"]
    assert "refused" in result


async def test_describe_topic_query_points_to_code_topic() -> None:
    async with scratch_database("mcp_help") as db:
        result = await _toolbox(db).call("describe", {"topic": "query"})
    assert result["code"]["more"] == "describe topic 'code'"
    for step in vocabulary().steps:
        assert step in result["code"]["allowed"]


def test_server_instructions_mention_pipeline_before_code() -> None:
    assert INSTRUCTIONS.index("pipeline") < INSTRUCTIONS.index("`code`")
    assert 'topic "code"' in INSTRUCTIONS


async def test_query_tool_description_mentions_pipeline_before_code() -> None:
    async with scratch_database("mcp_help") as db:
        tool = next(t for t in _toolbox(db).tools() if t.name == "query")
    text = tool.description
    assert text.index("pipeline") < text.index("'code'")
    assert "describe topic 'code'" in text
    assert "Beanie or Frame" in text


def test_code_page_intro_describes_code_alongside_pipeline() -> None:
    what = code_page()["what"]
    assert what.startswith("Beanie or Frame code")
    assert "pipeline" in what
    assert "explode" in what


def test_name_in_both_functions_and_operators_is_flagged_in_clashes() -> None:
    page = code_page()
    both = set(page["functions"]) & set(page["operators"])
    assert both
    assert sorted(page["clashes"]) == sorted(both)
    for name, text in page["clashes"].items():
        assert f"agg.{name}" in text


def test_examples_show_boolean_combinators_with_parentheses() -> None:
    page = code_page()
    examples = " ".join(e for g in page["groups"] for e in g["examples"])
    assert ") & (" in examples
    assert ") | (" in examples
    assert "~(" in examples
    assert any("parenthes" in m for m in page["mistakes"])


def test_models_note_explains_frame_and_links() -> None:
    note = code_page()["models"]
    assert "Frame(Orders)" in note
    assert "customer.name" in note


def test_examples_cover_conditional_count_array_length_and_totals() -> None:
    examples = " ".join(
        e for g in code_page()["groups"] for e in g["examples"]
    )
    for part in ("When(", "agg.Size(", "group_by().agg("):
        assert part in examples, part
