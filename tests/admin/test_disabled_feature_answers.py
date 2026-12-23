"""Feature tests: every route of a feature that is turned off answers 403 with the reason (Roman, decision 755 A)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import RunMode
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._features import EXPLAIN_ASSISTANT
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, SERVER_SECRET, AdminClient
from tests.support.database import init_on
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (OrdersRow,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


ASSISTANT_REASON = (
    "The assistant is off. It was turned off in the config file "
    "(assistant = false in [admin])."
)
ASSISTANT_ROUTES = [
    ("get", "/assistant/panel"),
    ("get", "/assistant/context"),
    ("post", "/assistant/ask"),
    ("post", "/assistant/decide"),
    ("post", "/assistant/mode"),
    ("post", "/assistant/new"),
]


@pytest.mark.parametrize("method,path", ASSISTANT_ROUTES)
async def test_a_route_of_the_assistant_that_is_off_is_403_with_the_reason(
    make_client: Callable[..., Any], method: str, path: str
) -> None:
    off: AdminClient = await make_client(AdminConfig(key=KEY, assistant=False))
    answer = await getattr(off, method)(
        path, headers={"X-CSRF-Token": csrf_token(KEY)}
    )
    assert answer.status_code == 403, path
    assert ASSISTANT_REASON in answer.text
    assert 'id="chat-toggle"' not in (await off.get("/")).text


async def test_a_route_of_the_assistant_that_is_on_is_not_refused_as_off(
    make_client: Callable[..., Any],
) -> None:
    on: AdminClient = await make_client(AdminConfig(key=KEY, assistant=True))
    answer = await on.get("/assistant/panel")
    assert answer.status_code == 200
    assert "The assistant is off." not in answer.text
    assert 'id="chat-toggle"' in (await on.get("/")).text


def test_the_docs_sentence_about_a_feature_that_is_off_is_what_the_panel_says() -> (
    None
):
    page = (
        REPOSITORY / "docs" / "batteries" / "admin-assistant.md"
    ).read_text(encoding="utf-8")
    sentence = next(
        line
        for line in page.splitlines()
        if line.startswith("When the assistant is off")
    )
    server_reason = (
        f"The assistant is off. {EXPLAIN_ASSISTANT[RunMode.SERVER]}"
    )
    assert f'"{server_reason}"' in sentence
    assert "answers 403 with the reason" in sentence
    assert "The notebook that is off" in sentence
    assert "the analysis of a collection without a model" in sentence
    assert "403 with the reason" in sentence.split("The notebook")[1]


async def test_nobody_signed_in_sees_no_assistant_link_in_the_server_mode(
    make_client: Callable[..., Any],
) -> None:
    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
        assistant=True,
    )
    client: AdminClient = await make_client(config, signed_in=False)
    page = await client.get("/login")
    assert page.status_code == 200
    assert 'id="chat-toggle"' not in page.text
    panel = await client.get("/assistant/panel")
    assert panel.status_code == 303
    assert panel.headers["location"].startswith("/login")
