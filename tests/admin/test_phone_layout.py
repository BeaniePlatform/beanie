"""Scenario tests for the admin account pages on a phone width (390 px): CSS and HTML contract."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from importlib import resources

import pytest

from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    css_rule_declarations,
    open_admin_client,
    phone_rule_declarations,
)
from tests.support.database import scratch_database

pytestmark = pytest.mark.scenario

CSS = (
    resources.files("beanie.platform.admin") / "static" / "admin.css"
).read_text(encoding="utf-8")
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


@pytest.fixture
async def root() -> AsyncIterator[AdminClient]:
    async with scratch_database("phone") as db:
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        await accounts.create_user(
            "root", [ADMINISTRATOR.name], password="a long password"
        )
        async with open_admin_client(db, CONFIG, signed_in=False) as client:
            reply = await client.post(
                "/login",
                data={"username": "root", "password": "a long password"},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert reply.status_code == 303
            page = await client.get("/")
            client.headers["x-csrf-token"] = csrf_from_html(page.text)
            yield client


def test_second_menu_on_a_phone_leaves_the_page_content_free() -> None:
    decls = phone_rule_declarations(CSS, ".sidebar2")
    assert ("position", "static") in decls
    assert ("height", "auto") in decls
    assert ("width", "100%") in decls


@pytest.mark.parametrize("page", ["/admin/users", "/admin/roles"])
async def test_account_tables_scroll_inside_their_panel(
    root: AdminClient, page: str
) -> None:
    html = (await root.get(page)).text
    assert re.search(
        r'<div class="panel scroll">\s*<table class="table">', html
    )


def test_list_of_all_tokens_stacks_into_two_columns_on_a_phone() -> None:
    decls = phone_rule_declarations(CSS, ".token-grid-all")
    assert ("grid-template-columns", "minmax(0, 1fr) minmax(0, 1fr)") in decls


async def test_users_password_form_stacks_cleanly_and_keeps_checkbox_unwrapped(
    root: AdminClient,
) -> None:
    html = (await root.get("/admin/users")).text
    assert 'class="user-pw-form"' in html
    form_decls = css_rule_declarations(CSS, ".user-pw-form")
    assert ("display", "flex") in form_decls
    assert ("flex-direction", "column") in form_decls
    check_decls = css_rule_declarations(CSS, ".user-pw-form .check")
    assert ("white-space", "nowrap") in check_decls


def test_document_detail_wraps_and_stacks_cleanly_on_a_phone() -> None:
    crumbs_decls = phone_rule_declarations(CSS, ".crumbs")
    assert ("flex-wrap", "wrap") in crumbs_decls

    doc_split_decls = phone_rule_declarations(CSS, ".doc-split")
    assert ("flex-direction", "column") in doc_split_decls

    doc_decls = phone_rule_declarations(CSS, ".doc-split .doc")
    assert ("width", "100%") in doc_decls
    assert ("min-width", "0") in doc_decls
    assert ("overflow-x", "auto") in doc_decls

    doc_side_decls = phone_rule_declarations(CSS, ".doc-side")
    assert ("width", "100%") in doc_side_decls


def test_schema_and_query_layouts_stack_on_a_phone() -> None:
    assert ("flex-direction", "column") in phone_rule_declarations(
        CSS, ".schema-split"
    )
    assert ("width", "100%") in phone_rule_declarations(CSS, ".schema-side")
    assert ("flex-direction", "column") in phone_rule_declarations(
        CSS, ".query-layout"
    )
    assert ("width", "100%") in phone_rule_declarations(CSS, ".query-side")
    assert ("flex-direction", "column") in phone_rule_declarations(
        CSS, ".query-cards"
    )
