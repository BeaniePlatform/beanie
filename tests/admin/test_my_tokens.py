"""Feature tests for the My tokens and admin Tokens pages: creation, rights bounds, listing, and revocation."""

from __future__ import annotations

import html
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    token_keeper = AccessRole(
        name="token-keeper",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.MANAGE_TOKENS},
    )
    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.EXPORT,
            Right.HISTORY,
        },
    )
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY},
    )
    for role in (token_keeper, editor, viewer):
        await found.create_role(role)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("ed", [editor.name], password=PASSWORD)
    await found.create_user("vi", [viewer.name], password=PASSWORD)
    await found.create_user("kim", [token_keeper.name], password=PASSWORD)
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start(**options: Any) -> AdminClient:
            if not first:
                first.append(
                    await make_client(CONFIG, signed_in=False, **options)
                )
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
    assert response.status_code == 303
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


def make_token_data(
    name: str = "laptop",
    rights: tuple[str, ...] = ("read", "aggregate"),
    expires: str = "30d",
) -> dict[str, Any]:
    return {
        "name": name,
        "way": "rights",
        "right": list(rights),
        "expires": expires,
    }


# -------------------------------------------------------------------- the form


async def test_the_form_offers_the_rights_of_the_role_and_no_mode(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    page = (await ed.get("/account/tokens")).text
    card = page.split('class="token-new"')[1]
    assert 'name="mode"' not in card
    assert ">What it may do<" in card
    for stored, label in (
        ("read", "View"),
        ("aggregate", "Query"),
        ("export", "Export"),
        ("history", "History"),
        ("insert", "Add"),
        ("update", "Change"),
    ):
        box = re.search(
            rf'<input[^>]*name="right"[^>]*value="{stored}"[^>]*>', card
        )
        assert box is not None, stored
        assert "disabled" not in box.group(0), stored
        assert f">{label}<" in card, label


async def test_the_form_marks_the_rights_above_the_role(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    card = (await ed.get("/account/tokens")).text.split('class="token-new"')[1]
    for stored in ("delete",):
        box = re.search(
            rf'<input[^>]*name="right"[^>]*value="{stored}"[^>]*>', card
        )
        assert box is not None, stored
        assert "disabled" in box.group(0), stored
    assert "Grey rights are above your roles (editor)." in card


async def test_view_and_query_are_ticked_and_the_rest_are_not(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    card = (await ed.get("/account/tokens")).text.split('class="token-new"')[1]
    ticked = set(re.findall(r'name="right" value="(\w+)"(?: checked)', card))
    assert ticked == {"read", "aggregate"}


async def test_the_form_never_offers_the_rights_of_administration(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    card = (await root.get("/account/tokens")).text.split('class="token-new"')[
        1
    ]
    assert "$admin" not in card
    assert "Manage users" not in card
    assert "Direct notebook" not in card


# ---------------------------------------------------------- making and showing


async def test_a_token_is_made_with_the_rights_chosen_and_shown_once(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await logged_in(server, "ed")
    page = await ed.post(
        "/account/tokens", data=make_token_data(rights=("read", "insert"))
    )
    assert page.status_code == 200
    secret_match = re.search(r"bmcp_[A-Za-z0-9_-]+", page.text)
    assert secret_match is not None
    secret = secret_match.group(0)
    assert "Copy it now. It is shown only once" in page.text
    again = await ed.get("/account/tokens")
    assert secret not in again.text
    (token,) = await accounts.tokens("ed")
    assert token.limit is not None
    assert token.limit.rights == frozenset({Right.READ, Right.CREATE})


async def test_a_right_above_the_role_is_refused_and_no_token_is_made(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await logged_in(server, "ed")
    response = await ed.post(
        "/account/tokens", data=make_token_data(rights=("read", "delete"))
    )
    assert response.status_code == 400
    assert "bmcp_" not in response.text
    assert "Delete" in response.text
    assert await accounts.tokens("ed") == []


async def test_a_right_of_administration_is_refused(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/account/tokens",
        data=make_token_data(rights=("read", "$admin:users")),
    )
    assert response.status_code == 400
    assert "bmcp_" not in response.text
    assert "notice-danger" in response.text
    assert "Manage users" in response.text
    assert await accounts.tokens("root") == []


async def test_a_token_with_no_right_ticked_is_a_form_error(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await logged_in(server, "ed")
    response = await ed.post(
        "/account/tokens", data=make_token_data(rights=())
    )
    assert response.status_code == 400
    assert "Choose at least one right." in response.text
    assert await accounts.tokens("ed") == []


async def test_the_old_mode_field_is_not_read(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await logged_in(server, "ed")
    response = await ed.post(
        "/account/tokens",
        data={"name": "old", "mode": "full", "expires": "30d"},
    )
    assert response.status_code == 400
    assert "notice-danger" in response.text
    assert await accounts.tokens("ed") == []


# -------------------------------------------------------------------- the list


async def test_the_list_names_the_rights_of_each_token(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    await ed.post(
        "/account/tokens", data=make_token_data("one", ("read", "update"))
    )
    page = (await ed.get("/account/tokens")).text
    table = page.split('class="schema-card token-list"')[1]
    head_match = re.search(r'<div class="schema-head[^"]*">(.*?)</div>', table)
    assert head_match is not None
    assert re.findall(r"<span>([\w /]+)</span>", head_match.group(1)) == [
        "client",
        "rights",
        "expires / last used",
    ]
    assert ">View<" in table
    assert ">Change<" in table
    assert ">Revoke<" in table


# -------------------------------------------------------------------- revoking


async def test_a_token_is_revoked_by_its_owner_and_stops_working(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await logged_in(server, "ed")
    page = await ed.post("/account/tokens", data=make_token_data())
    secret_match = re.search(r"bmcp_[A-Za-z0-9_-]+", page.text)
    assert secret_match is not None
    secret = secret_match.group(0)
    assert await accounts.find_token(secret) is not None
    sent = await ed.post("/account/tokens/revoke", data={"name": "laptop"})
    assert sent.status_code == 303
    assert await accounts.find_token(secret) is None


async def test_nobody_revokes_the_token_of_another_by_this_page(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await logged_in(server, "ed")
    vi = await logged_in(server, "vi")
    await ed.post("/account/tokens", data=make_token_data())
    sent = await vi.post("/account/tokens/revoke", data={"name": "laptop"})
    assert sent.status_code == 400
    assert "notice-danger" in sent.text
    assert "laptop" in sent.text
    assert len(await accounts.tokens("ed")) == 1


# -------------------------------------------------- Manage tokens: everybody's


async def test_the_holder_of_manage_tokens_sees_the_tokens_of_others(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    await ed.post("/account/tokens", data=make_token_data("laptop"))
    kim = await logged_in(server, "kim")
    page = await kim.get("/admin/tokens")
    assert page.status_code == 200
    assert "laptop" in page.text
    assert "ed" in page.text
    assert "bmcp_" not in page.text


async def test_the_holder_revokes_the_token_of_another_person(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await logged_in(server, "ed")
    made = await ed.post("/account/tokens", data=make_token_data("laptop"))
    secret_match = re.search(r"bmcp_[A-Za-z0-9_-]+", made.text)
    assert secret_match is not None
    secret = secret_match.group(0)
    kim = await logged_in(server, "kim")
    sent = await kim.post(
        "/admin/tokens/revoke", data={"user": "ed", "name": "laptop"}
    )
    assert sent.status_code == 303
    assert await accounts.tokens("ed") == []
    assert await accounts.find_token(secret) is None


async def test_the_holder_cannot_make_a_token_for_another_person(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    kim = await logged_in(server, "kim")
    sent = await kim.post(
        "/admin/tokens", data={"user": "ed", **make_token_data("sneaky")}
    )
    assert sent.status_code in (404, 405)
    assert await accounts.tokens("ed") == []


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/admin/tokens"),
        ("post", "/admin/tokens/revoke"),
    ],
)
async def test_a_person_without_the_right_gets_403_with_its_name(
    server: Callable[..., Any], method: str, path: str
) -> None:
    ed = await logged_in(server, "ed")
    response = await getattr(ed, method)(
        path,
        **({"data": {"user": "vi", "name": "x"}} if method == "post" else {}),
    )
    assert response.status_code == 403
    assert "You need the right Manage tokens." in response.text


async def test_the_menu_shows_the_page_only_to_the_holder(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    kim = await logged_in(server, "kim")
    assert 'href="/admin/tokens"' not in (await ed.get("/")).text
    assert 'href="/admin/tokens"' in (await kim.get("/")).text


async def test_the_built_in_admin_role_holds_manage_tokens(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    assert (await root.get("/admin/tokens")).status_code == 200


async def test_the_old_mode_still_exists_nowhere_on_the_page(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    page = (await ed.get("/account/tokens")).text
    assert "no-delete" not in page
    assert 'value="read-only"' not in page


# ------------------------------------------------------------ layout & wording


async def test_the_rights_are_grouped(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    card = (await root.get("/account/tokens")).text.split('class="token-new"')[
        1
    ]
    titles = re.findall(r'class="token-group-title">(\w+)<', card)
    assert titles == ["Read", "Write", "Delete"]
    values = re.findall(r'name="right" value="([^"]+)"', card)
    assert values == [
        "read",
        "aggregate",
        "export",
        "history",
        "insert",
        "update",
        "delete",
    ]


async def test_an_empty_list_says_where_to_make_a_token(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    page = (await ed.get("/account/tokens")).text
    assert "No tokens yet. Make the first one with the form" in page
    kim = await logged_in(server, "kim")
    admin_page = (await kim.get("/admin/tokens")).text
    assert (
        "No tokens yet. People make their own on the page My tokens."
        in admin_page
    )


async def test_a_name_that_is_taken_gives_a_sentence_with_a_full_stop(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    await ed.post("/account/tokens", data=make_token_data("claude-desktop"))
    again = await ed.post(
        "/account/tokens", data=make_token_data("claude-desktop")
    )
    assert again.status_code == 400
    assert (
        "already has a token named 'claude-desktop'. Revoke it first"
        in html.unescape(again.text)
    )


async def test_the_menu_text_for_a_person_who_manages_nobody_is_neutral(
    server: Callable[..., Any],
) -> None:
    kim = await logged_in(server, "kim")
    page = (await kim.get("/account/tokens")).text
    assert "Only people with an admin role" not in page
    assert "Needs the right Manage users, or to be an administrator." in page


# -------------------------------------------- the three ways to give rights


async def test_the_form_offers_the_two_ways_and_the_first_is_ticked(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    card = (await ed.get("/account/tokens")).text.split('class="token-new"')[1]
    assert re.search(r'name="way" value="mine"[^>]*checked', card)
    assert 'name="way" value="rights"' in card
    assert ">Same as mine<" in card


async def test_a_token_the_same_as_its_person_is_the_default(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await logged_in(server, "ed")
    page = await ed.post(
        "/account/tokens", data={"name": "mine", "expires": "30d"}
    )
    assert page.status_code == 200
    (token,) = await accounts.tokens("ed")
    assert token.limit is None


# -------------------------------------------- marking a role for token presets


async def test_the_role_form_marks_a_role_for_tokens(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    form = (await root.get("/admin/roles/new")).text
    assert "May be used for tokens" in form
    sent = await root.post(
        "/admin/roles/add",
        data={
            "name": "reader-for-tokens",
            "mode": "read-only",
            "collections": "all",
            "all": ["READ", "QUERY"],
            "for_tokens": "on",
        },
    )
    assert sent.status_code == 303
    assert (await accounts.get_role("reader-for-tokens")).for_tokens is True
    again = await root.post(
        "/admin/roles/add",
        data={
            "name": "reader-for-tokens",
            "replace": "1",
            "mode": "read-only",
            "collections": "all",
            "all": ["READ", "QUERY"],
        },
    )
    assert again.status_code == 303
    assert (await accounts.get_role("reader-for-tokens")).for_tokens is False
