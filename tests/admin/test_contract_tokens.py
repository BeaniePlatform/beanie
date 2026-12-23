"""Contract tests for admin panel tokens (contracts/product/admin-tokens.md)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from html import unescape
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.contract

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


def words(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    orders_only = AccessRole(
        name="orders-only",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.QUERY},
    )
    report_reader = AccessRole(
        name="report-reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"), Name("customers"), Name("invoices")),
        rights={Right.READ, Right.QUERY},
        for_tokens=True,
    )
    token_keeper = AccessRole(
        name="token-keeper",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.MANAGE_TOKENS},
    )
    plain = AccessRole(
        name="plain",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
    )
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY},
    )
    for role in (
        orders_only,
        report_reader,
        token_keeper,
        plain,
        editor,
        viewer,
    ):
        await found.create_role(role)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("ann", [editor.name], password=PASSWORD)
    await found.create_user("pam", [orders_only.name], password=PASSWORD)
    await found.create_user("keeper", [token_keeper.name], password=PASSWORD)
    await found.create_user("ed2", [viewer.name], password=PASSWORD)
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start() -> AdminClient:
            if not first:
                first.append(await make_client(CONFIG, signed_in=False))
                return first[0]
            client = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=first[0].app),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                )
            )
            client.app = first[0].app
            return client

        yield start


async def logged_in(server: Callable[..., Any], name: str) -> AdminClient:
    client = await server()
    response = await client.post(
        "/login",
        data={"username": name, "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert response.status_code == 303, name
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


def secret_of(html: str) -> str | None:
    found = re.search(r"bmcp_[A-Za-z0-9_-]{10,}", html)
    return found.group(0) if found else None


# ------------------------------------------------------------ correct paths


async def test_TOK_OK_01_the_page_of_my_tokens(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.get("/account/tokens")
    assert response.status_code == 200
    page = words(response.text)
    assert "My tokens" in page


async def test_TOK_OK_02_a_token_the_same_as_mine_is_shown_once(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={"name": "laptop", "way": "mine", "expires": "90d"},
    )
    assert response.status_code == 200
    secret = secret_of(response.text)
    assert secret is not None
    assert "YOUR-MCP-SERVER" in response.text
    again = await ann.get("/account/tokens")
    assert secret not in again.text
    assert "laptop" in again.text
    [token] = await accounts.tokens("ann")
    assert token.name == "laptop"


async def test_TOK_OK_06_a_token_with_chosen_rights(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={
            "name": "small",
            "way": "rights",
            "right": ["read", "aggregate"],
            "expires": "never",
        },
    )
    assert response.status_code == 200
    [token] = await accounts.tokens("ann")
    assert token.expires is None
    assert token.limit is not None
    assert token.limit.rights == frozenset({Right.READ, Right.QUERY})


async def test_TOK_OK_07_a_person_revokes_their_own_token(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ann = await logged_in(server, "ann")
    await ann.post(
        "/account/tokens",
        data={"name": "old", "way": "mine", "expires": "90d"},
    )
    response = await ann.post("/account/tokens/revoke", data={"name": "old"})
    assert response.status_code == 303
    assert response.headers["location"].endswith("flash=revoked")
    assert await accounts.tokens("ann") == []


async def test_TOK_OK_08_a_holder_of_manage_tokens_sees_all_tokens(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.create_token("ann", "laptop")
    keeper = await logged_in(server, "keeper")
    response = await keeper.get("/admin/tokens")
    assert response.status_code == 200
    page = words(response.text)
    assert "ann" in page
    assert "laptop" in page
    assert "bmcp_" not in response.text


async def test_TOK_OK_09_a_holder_revokes_the_token_of_another(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.create_token("ann", "laptop")
    keeper = await logged_in(server, "keeper")
    response = await keeper.post(
        "/admin/tokens/revoke", data={"user": "ann", "name": "laptop"}
    )
    assert response.status_code == 303
    assert await accounts.tokens("ann") == []


async def test_TOK_OK_10_the_token_works_as_long_as_the_person_holds_it(
    accounts: Accounts,
) -> None:
    secret, _ = await accounts.create_token("ann", "laptop")
    found = await accounts.find_token(secret)
    assert found is not None
    assert found.name == "ann"
    await accounts.delete_user("ann")
    assert await accounts.find_token(secret) is None


# ----------------------------------------------------------------- refusals


async def test_TOK_NO_01_a_name_that_is_in_use_is_refused(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    data = {"name": "laptop", "way": "mine", "expires": "90d"}
    await ann.post("/account/tokens", data=data)
    response = await ann.post("/account/tokens", data=data)
    assert response.status_code == 400
    page = words(response.text)
    assert "'ann' already has a token named 'laptop'" in page
    assert "Revoke it first, or use another name." in page


async def test_TOK_NO_02_a_bad_name_is_refused(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={"name": "my laptop!", "way": "mine", "expires": "90d"},
    )
    assert response.status_code == 400
    assert "'my laptop!' is not a usable token name" in words(response.text)


async def test_TOK_NO_03_an_expiry_that_is_not_offered(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={"name": "x", "way": "mine", "expires": "7d"},
    )
    assert response.status_code == 400
    assert "choose one of the expiry times offered" in words(response.text)


async def test_TOK_NO_04_a_way_that_is_not_offered(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={"name": "x", "way": "magic", "expires": "90d"},
    )
    assert response.status_code == 400
    assert "choose one of the ways offered" in words(response.text)


async def test_TOK_NO_05_the_old_field_mode_is_gone(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={"name": "x", "way": "mine", "expires": "90d", "mode": "full"},
    )
    assert response.status_code == 400
    page = words(response.text)
    assert "the field mode is gone: a token gets its rights in one of" in page
    assert "Choose Same as mine, or Choose rights." in page


async def test_TOK_NO_09_a_right_above_the_role_is_refused(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={
            "name": "x",
            "way": "rights",
            "right": ["read", "delete"],
            "expires": "90d",
        },
    )
    assert response.status_code == 400
    page = words(response.text)
    assert "Delete" in page
    assert await accounts.tokens("ann") == []


async def test_TOK_NO_10_a_token_needs_a_right(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={"name": "x", "way": "rights", "expires": "90d"},
    )
    assert response.status_code == 400
    assert "Choose at least one right." in words(response.text)


async def test_TOK_NO_11_a_token_holds_data_rights_only(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={
            "name": "x",
            "way": "rights",
            "right": ["$admin:users"],
            "expires": "90d",
        },
    )
    assert response.status_code == 400
    page = words(response.text)
    assert (
        "a token cannot hold Manage users: it holds data rights only" in page
    )


async def test_TOK_NO_12_a_right_that_is_not_in_the_list(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens",
        data={
            "name": "x",
            "way": "rights",
            "right": ["nosuch"],
            "expires": "90d",
        },
    )
    assert response.status_code == 400
    assert "'nosuch' is not a right of the list" in words(response.text)


async def test_TOK_NO_13_an_unknown_token_is_not_revoked(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/tokens/revoke", data={"name": "nosuch"}
    )
    assert response.status_code == 400
    assert "'ann' has no token named 'nosuch'" in words(response.text)


async def test_TOK_NO_14_without_manage_tokens_the_page_of_all_is_403(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.create_token("ann", "laptop")
    ed2 = await logged_in(server, "ed2")
    got = await ed2.get("/admin/tokens")
    assert got.status_code == 403
    page = words(got.text)
    assert "You need the right Manage tokens." in page
    assert "This is for people who manage tokens" in page
    revoke = await ed2.post(
        "/admin/tokens/revoke", data={"user": "ann", "name": "laptop"}
    )
    assert revoke.status_code == 403
    assert len(await accounts.tokens("ann")) == 1


async def test_TOK_NO_15_a_holder_cannot_make_a_token_for_another(
    server: Callable[..., Any],
) -> None:
    keeper = await logged_in(server, "keeper")
    response = await keeper.post(
        "/admin/tokens",
        data={"user": "ann", "name": "x", "way": "mine", "expires": "90d"},
    )
    assert response.status_code in (404, 405)


async def test_TOK_NO_16_an_unknown_token_of_another_is_not_revoked(
    server: Callable[..., Any],
) -> None:
    keeper = await logged_in(server, "keeper")
    response = await keeper.post(
        "/admin/tokens/revoke", data={"user": "ann", "name": "nosuch"}
    )
    assert response.status_code == 400
    assert "'ann' has no token named 'nosuch'" in words(response.text)


async def test_TOK_NO_17_a_post_without_the_csrf_token_is_refused(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    ann.headers.pop("x-csrf-token")
    response = await ann.post(
        "/account/tokens",
        data={"name": "x", "way": "mine", "expires": "90d"},
    )
    assert response.status_code == 403


async def test_TOK_NO_18_a_token_of_a_removed_person_does_not_work(
    accounts: Accounts,
) -> None:
    secret, _ = await accounts.create_token("pam", "feed")
    await accounts.delete_user("pam")
    assert await accounts.find_token(secret) is None


async def test_TOK_NO_19_the_pages_do_not_exist_outside_the_server_mode(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    assert (await local.get("/account/tokens")).status_code == 404
    assert (await local.get("/admin/tokens")).status_code == 404
