"""Unit tests for EditPages: model validation of a change and collection permissions."""

from __future__ import annotations

from collections.abc import Awaitable
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.responses import HTMLResponse
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase
from starlette.requests import Request

from beanie import Document
from beanie._modes import Mode, RunMode
from beanie._rights import Right
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._app import AdminState, PageRenderer
from beanie.platform.admin._edit_pages import EditPages
from beanie.platform.admin._models import ModelCatalog
from beanie.platform.admin._security import KeyAuth
from tests.support.database import init_on

pytestmark = pytest.mark.unit


class Gadget(Document):
    name: str
    price: float = Field(ge=0)
    kind: str = "tool"
    tags: list[str] = Field(default_factory=list)

    class Settings:
        name = "gadgets"


class Order(Document):
    status: str = ""

    class Settings:
        name = "orders"


def _unused_render(*args: Any, **kwargs: Any) -> Awaitable[HTMLResponse]:
    raise AssertionError("not rendered")


def _pages_for(admin: type[ModelAdmin] | None = None) -> EditPages:
    catalog = ModelCatalog.build(
        [Gadget], {Gadget: admin} if admin else {Gadget: ModelAdmin}
    )
    return EditPages(SimpleNamespace(models=catalog), _unused_render)


def _plain_pages() -> EditPages:
    catalog = ModelCatalog.build([], {})
    return EditPages(SimpleNamespace(models=catalog), _unused_render)


def _changes(set_: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(set=set_)


async def test_a_model_refuses_a_value_that_does_not_fit_it(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, Gadget)
    pages = _pages_for()
    document = {"name": "Anvil", "price": 3.0, "kind": "tool"}
    assert (
        pages.model_problems("gadgets", document, _changes({"price": 4.0}))
        == []
    )
    bad_price = pages.model_problems(
        "gadgets", document, _changes({"price": -1.0})
    )
    assert any(
        "price" in p and "greater than or equal to 0" in p for p in bad_price
    ), bad_price


def test_without_a_model_nothing_is_checked() -> None:
    assert (
        _plain_pages().model_problems("gadgets", {}, _changes({"count": 1}))
        == []
    )


async def test_the_whole_document_is_judged(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, Gadget)
    broken = {"name": "Anvil", "price": -3.0, "kind": "tool"}
    [line] = _pages_for().model_problems(
        "gadgets", broken, _changes({"kind": "hammer"})
    )
    assert "price" in line


async def test_a_collection_the_service_does_not_list_is_not_allowed(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["orders"].insert_one({"status": "paid"})
    await init_on(scratch_db, Order)
    config = AdminConfig(key="edit-pages-units-test-key", mode=Mode.NO_DELETE)
    state = AdminState(
        config=config,
        database=scratch_db,
        models=ModelCatalog.build([Order], {Order: ModelAdmin}),
    )
    render = PageRenderer(state, config, KeyAuth(config.key), RunMode.LOCAL)
    pages = EditPages(state, render)
    request = Request(
        {"type": "http", "method": "GET", "path": "/", "headers": []}
    )

    allowed_service, refusal = await pages.opened(
        request, "orders", Right.EDIT
    )
    assert allowed_service is not None
    assert refusal is None

    denied_service, denied = await pages.opened(
        request, "orders", Right.DELETE
    )
    assert denied_service is None
    assert denied is not None
    assert denied.status_code == 403
    denied_body = bytes(denied.body).decode()
    assert "This is not allowed here" in denied_body
    assert (
        "Delete is not among the rights you hold on &#39;orders&#39;. "
        "Your rights here: Add, Change, Export, History, Query, View. "
        "Ask for the missing right."
    ) in denied_body

    missing_service, missing = await pages.opened(
        request, "ghosts", Right.EDIT
    )
    assert missing_service is None
    assert missing is not None
    assert missing.status_code == 404
    assert "There is no such collection" in bytes(missing.body).decode()
