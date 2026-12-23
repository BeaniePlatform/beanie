"""Feature test (SEC-AUDIT S3-011): the code form `Frame(Model)` of a model
that links to a closed collection never names that collection, which the model
page hides on purpose."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from beanie import Document
from beanie.fields import Link
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.feature

CLOSED = "s3_secret_customers"
OPEN = "s3_open_orders"
PLAIN = "s3_plain_orders"


class SecretCustomer(Document):
    name: str = ""

    class Settings:
        name = CLOSED


class OpenOrder(Document):
    number: int = 0
    customer: Link[SecretCustomer] | None = None

    class Settings:
        name = OPEN


class PlainOrder(Document):
    number: int = 0

    class Settings:
        name = PLAIN


@pytest.fixture
async def toolbox() -> AsyncIterator[Toolbox]:
    async with scratch_database("s3_closed_link") as db:
        await init_on(
            db, SecretCustomer, OpenOrder, PlainOrder, skip_indexes=True
        )
        await OpenOrder(number=1).insert()
        await PlainOrder(number=1).insert()
        yield LocalAssistant(
            db,
            f"{OPEN}:view,query",
            f"{PLAIN}:view,query",
            models=[OpenOrder, PlainOrder, SecretCustomer],
        ).box


async def test_the_model_page_and_the_code_form_both_keep_the_closed_name_back(
    toolbox: Toolbox,
) -> None:
    page = await toolbox.call(
        "describe", {"topic": "models", "model": "OpenOrder"}
    )
    assert page["ok"] is True
    assert CLOSED not in str(page)
    answer = await toolbox.call("query", {"code": "Frame(OpenOrder).limit(1)"})
    # refused loudly, with a way forward, and without the closed name
    assert answer["ok"] is False
    assert answer["error"]
    assert answer["hint"]
    assert CLOSED not in str(answer)


async def test_the_model_form_of_a_model_without_the_link_still_works(
    toolbox: Toolbox,
) -> None:
    answer = await toolbox.call(
        "query", {"code": "Frame(PlainOrder).limit(1)"}
    )
    assert answer["ok"] is True, answer
