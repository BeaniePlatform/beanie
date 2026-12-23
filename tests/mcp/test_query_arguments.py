"""Feature tests: each argument of the `query` tool acts or is refused with a hint, never dropped silently."""

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant as _LocalAssistant

pytestmark = pytest.mark.feature


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (OrdersRow,)


class LocalAssistant(_LocalAssistant):
    """The assistant of these tests: it serves the models above unless it is
    given others."""

    def __init__(
        self,
        db: AsyncDatabase[Any],
        *grant: Any,
        models: Sequence[type[Document]] = MODELS,
        **options: Any,
    ) -> None:
        super().__init__(db, *grant, models=models, **options)


READ = "orders:view,query"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_query_arguments") as db:
        await init_on(db, *MODELS, skip_indexes=True)
        await db["orders"].insert_many(
            [{"number": i, "status": "paid"} for i in range(20)]
        )
        yield db


async def _with_saved(shop: AsyncDatabase[Any]) -> LocalAssistant:
    assistant = LocalAssistant(shop, READ)
    saved = await assistant.call(
        "saved",
        {
            "action": "save",
            "name": "everything",
            "collection": "orders",
            "pipeline": [],
        },
    )
    assert saved["ok"] is True
    return assistant


async def test_limit_cuts_the_rows_of_a_saved_query(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = await _with_saved(shop)
    answer = await assistant.call("query", {"saved": "everything", "limit": 2})
    assert answer["ok"] is True
    assert answer["count"] == 2
    assert answer["limit"] == 2
    assert answer["truncated"] is True


async def test_limit_cuts_the_rows_of_a_recipe(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ)
    answer = await assistant.call(
        "query",
        {
            "recipe": "sample_docs",
            "args": {"collection": "orders"},
            "limit": 2,
        },
    )
    assert answer["ok"] is True
    assert answer["count"] == 2
    assert answer["limit"] == 2


async def test_show_is_kept_for_a_saved_query_and_for_a_recipe(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = await _with_saved(shop)
    show = {"as": "table"}
    saved = await assistant.call(
        "query", {"saved": "everything", "show": show}
    )
    recipe = await assistant.call(
        "query",
        {
            "recipe": "sample_docs",
            "args": {"collection": "orders"},
            "show": show,
        },
    )
    assert saved["query"]["show"] == show
    assert recipe["query"]["show"] == show


async def test_limit_is_kept_in_the_plan_of_a_saved_query(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = await _with_saved(shop)
    answer = await assistant.call(
        "query", {"saved": "everything", "limit": 2, "plan_only": True}
    )
    assert answer["ok"] is True
    assert answer["query"]["limit"] == 2


@pytest.mark.parametrize(
    "source, noun",
    [
        ({"code": 'frame("orders")'}, "the code"),
        (
            {"recipe": "sample_docs", "args": {"collection": "orders"}},
            "the recipe",
        ),
        ({"saved": "everything"}, "the saved query"),
    ],
    ids=["code", "recipe", "saved"],
)
async def test_a_pipeline_next_to_another_source_is_refused(
    shop: AsyncDatabase[Any], source: dict[str, Any], noun: str
) -> None:
    assistant = await _with_saved(shop)
    answer = await assistant.call(
        "query", {**source, "pipeline": [{"$match": {"number": 1}}]}
    )
    assert answer == {
        "ok": False,
        "error": f"'pipeline' cannot be used together with {noun}",
        "hint": f"Use 'pipeline' only with 'collection'; {noun} already "
        "gives the whole query.",
    }


@pytest.mark.parametrize(
    "key, value",
    [("recipe", ["sample_docs"]), ("saved", 5), ("code", 5)],
    ids=["recipe", "saved", "code"],
)
async def test_a_source_that_is_not_text_is_refused_by_its_name(
    shop: AsyncDatabase[Any], key: str, value: Any
) -> None:
    assistant = LocalAssistant(shop, READ)
    answer = await assistant.call("query", {key: value})
    assert answer == {
        "ok": False,
        "error": f"'{key}' must be text",
        "hint": f"Pass '{key}' as text, not as another type.",
    }


async def test_a_recipe_that_is_not_text_is_refused_by_describe_too(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ)
    answer = await assistant.call(
        "describe", {"topic": "recipes", "recipe": ["sample_docs"]}
    )
    assert answer == {
        "ok": False,
        "error": "'recipe' must be text",
        "hint": "Pass 'recipe' as text, not as another type.",
    }


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("saved", {"action": "show", "name": 5}),
        ("saved", {"action": "delete", "name": ["old"]}),
        ("describe", {"topic": "collection", "collection": 5}),
    ],
    ids=["show-name", "delete-name", "describe-collection"],
)
async def test_every_text_argument_has_the_same_wrong_type_answer(
    shop: AsyncDatabase[Any], tool: str, arguments: dict[str, Any]
) -> None:
    assistant = LocalAssistant(shop, READ)
    answer = await assistant.call(tool, arguments)
    key = "name" if tool == "saved" else "collection"
    assert answer == {
        "ok": False,
        "error": f"'{key}' must be text",
        "hint": f"Pass '{key}' as text, not as another type.",
    }


async def test_the_example_in_the_hint_for_wrong_args_is_one_that_works(
    shop: AsyncDatabase[Any],
) -> None:
    """SEC-AUDIT S3-023: the hint for `args` that is not an object shows
    arguments of the recipe that was asked for."""
    assistant = LocalAssistant(shop, READ)
    answer = await assistant.call(
        "query", {"recipe": "top_values", "args": "status"}
    )
    assert answer["ok"] is False
    hint = answer["hint"]
    start, end = hint.index("{"), hint.rindex("}") + 1
    example = json.loads(hint[start:end])
    page = await assistant.call(
        "describe", {"topic": "recipes", "recipe": "top_values"}
    )
    names = {param["name"] for param in page["params"]}
    assert example
    assert set(example) <= names
