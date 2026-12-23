"""Feature test (SEC-AUDIT S3-028): a model whose class name is the name of an
aggregation (`Count`) is never built from the text of a client; the code form
is text that is read and never run."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import field_validator
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.feature

BUILT: list[str] = []
"""The values the validator of the model was asked about."""


class Count(Document):
    label: str = ""

    @field_validator("label")
    @classmethod
    def _note(cls, value: str) -> str:
        BUILT.append(value)
        return value

    class Settings:
        name = "s3_counts"


class In(Document):
    value: int = 0

    class Settings:
        name = "s3_ins"


class Sale(Document):
    status: str = ""

    class Settings:
        name = "s3_sales"


@pytest.fixture
async def database() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("s3_count_model") as db:
        await init_on(db, Count, In, Sale, skip_indexes=True)
        await db["s3_sales"].insert_many(
            [{"status": "paid"} for _ in range(3)]
        )
        yield db


async def test_a_client_text_never_runs_the_validators_of_a_model(
    database: AsyncDatabase[Any],
) -> None:
    BUILT.clear()
    assistant = LocalAssistant(
        database,
        "s3_sales:view,query",
        "s3_counts:view,query",
        models=[Count, Sale],
    )
    answer = await assistant.call(
        "query",
        {
            "code": 'frame("s3_sales").group_by("status").agg('
            'n=Count(label="client-text"))'
        },
    )
    assert BUILT == []
    assert isinstance(answer["ok"], bool)  # a tool answer, not a crash


async def test_calling_a_model_named_like_an_aggregation_says_so(
    database: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(
        database,
        "s3_sales:view,query",
        "s3_counts:view,query",
        models=[Count, Sale],
    )
    answer = await assistant.call(
        "query",
        {"code": 'frame("s3_sales").group_by("status").agg(n=Count())'},
    )
    assert answer["ok"] is False
    assert answer["error"].startswith(
        "calling Count is not allowed: Count is a model here, not the "
        "aggregation"
    )
    assert "agg.Count()" in answer["hint"]
    assert "Allowed" not in answer["hint"]  # it does not contradict itself

    # the way the hint says works
    spelled = await assistant.call(
        "query",
        {"code": 'frame("s3_sales").group_by("status").agg(n=agg.Count())'},
    )
    assert spelled["ok"] is True, spelled


async def test_calling_a_model_named_like_a_filter_operator_says_so(
    database: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(
        database,
        "s3_sales:view,query",
        "s3_ins:view,query",
        models=[In, Sale],
    )
    answer = await assistant.call(
        "query",
        {"code": 'frame("s3_sales").filter(In("status", ["paid"]))'},
    )
    assert answer["ok"] is False
    assert answer["error"].startswith(
        "calling In is not allowed: In is a model here, not the filter "
        "operator"
    )
    assert "another name" in answer["hint"]
