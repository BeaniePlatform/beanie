"""A person keeps at most 100 saved queries, in every mode, a read-only token included."""

from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant as _LocalAssistant
from tests.support.mcp import assert_refused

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
LIMIT = 100
ON_ORDERS: dict[str, Any] = {"collection": "orders", "pipeline": []}


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_saved_limit") as db:
        await init_on(db, *MODELS, skip_indexes=True)
        await db["orders"].insert_many([{"number": i} for i in range(3)])
        yield db


async def _save(
    assistant: LocalAssistant, name: str, **extra: Any
) -> dict[str, Any]:
    return await assistant.call(
        "saved", {"action": "save", "name": name, **ON_ORDERS, **extra}
    )


async def _fill(assistant: LocalAssistant, count: int) -> None:
    for number in range(count):
        answer = await _save(assistant, f"q{number}")
        assert answer == {"ok": True, "saved_as": f"q{number}"}


async def test_the_read_only_token_keeps_the_tool_and_saves_up_to_the_limit(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ, owner="rob")
    assert "saved" in assistant.tools
    assert "change" not in assistant.tools
    await _fill(assistant, LIMIT)
    listed = await assistant.call("saved", {"action": "list"})
    assert len(listed["queries"]) == LIMIT


async def test_the_next_query_is_refused_with_a_hint_and_nothing_is_kept(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ, owner="rob")
    await _fill(assistant, LIMIT)
    refused = await _save(assistant, "one_more")
    assert_refused(refused, "100")
    assert "Delete a saved query" in refused["hint"]
    listed = await assistant.call("saved", {"action": "list"})
    assert len(listed["queries"]) == LIMIT
    assert "one_more" not in [q["name"] for q in listed["queries"]]


async def test_saving_a_name_again_at_the_limit_replaces_it(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ, owner="rob")
    await _fill(assistant, LIMIT)
    again = await _save(assistant, "q7", description="new text")
    assert again == {"ok": True, "saved_as": "q7"}
    shown = await assistant.call("saved", {"action": "show", "name": "q7"})
    assert shown["description"] == "new text"


async def test_deleting_one_makes_room_for_the_next(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ, owner="rob")
    await _fill(assistant, LIMIT)
    await assistant.call("saved", {"action": "delete", "name": "q3"})
    assert (await _save(assistant, "one_more"))["ok"] is True


async def test_the_limit_is_for_each_person(
    shop: AsyncDatabase[Any],
) -> None:
    rob = LocalAssistant(shop, READ, owner="rob")
    await _fill(rob, LIMIT)
    ann = LocalAssistant(shop, READ, owner="ann", store=rob.session.store)
    assert (await _save(ann, "mine"))["ok"] is True
    assert_refused(await _save(rob, "one_more"), "100")
