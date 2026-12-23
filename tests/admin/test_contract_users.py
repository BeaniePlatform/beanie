"""Contract tests for admin panel users (contracts/product/admin-users.md)."""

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
OTHER = "another long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


def words(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    orders_clerk = AccessRole(
        name="orders-clerk",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.EDIT, Right.MANAGE_USERS},
    )
    nb_admin = AccessRole(
        name="nb-admin",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.READ, Right.EDIT, Right.MANAGE_USERS, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    manager = AccessRole(
        name="manager",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.DELETE,
            Right.MANAGE_USERS,
        },
    )
    orders_reader = AccessRole(
        name="orders-reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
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
        orders_clerk,
        nb_admin,
        manager,
        orders_reader,
        editor,
        viewer,
    ):
        await found.create_role(role)
    await found.create_user("oli", [orders_reader.name], password=PASSWORD)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("mgr", [manager.name], password=PASSWORD)
    await found.create_user("lim", [orders_clerk.name], password=PASSWORD)
    await found.create_user("nb", [nb_admin.name], password=PASSWORD)
    await found.create_user("ed", [editor.name], password=PASSWORD)
    await found.create_user("ann", [editor.name], password=PASSWORD)
    await found.create_user("viv", [viewer.name], password=PASSWORD)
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


async def logged_in(
    server: Callable[..., Any], name: str, password: str = PASSWORD
) -> AdminClient:
    client = await server()
    response = await client.post(
        "/login",
        data={"username": name, "password": password},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert response.status_code == 303, name
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


# ------------------------------------------------------------ correct paths


async def test_USR_OK_01_the_list_shows_every_person(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    response = await root.get("/admin/users")
    assert response.status_code == 200
    page = words(response.text)
    assert "Users" in page
    assert "root (you)" in page
    assert "ann" in page
    assert "New user" in page


async def test_USR_OK_02_a_new_person_can_log_in(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/add",
        data={"name": "newbie", "role": "viewer", "password": OTHER},
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("flash=created")
    user = await accounts.get_user("newbie")
    assert user is not None
    assert user.roles == ("viewer",)
    await logged_in(server, "newbie", OTHER)


async def test_USR_OK_03_a_person_without_a_password_cannot_log_in(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/add", data={"name": "nopass", "role": "viewer"}
    )
    assert response.status_code == 303
    client = await server()
    login = await client.post(
        "/login",
        data={"username": "nopass", "password": "anything long enough"},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert login.status_code != 303


async def test_USR_OK_04_a_new_role_works_at_once_in_the_same_session(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    ann = await logged_in(server, "ann")
    before = await ann.get("/admin/users")
    assert before.status_code == 403
    response = await root.post(
        "/admin/users/role", data={"name": "ann", "role": "orders-clerk"}
    )
    assert response.status_code == 303
    updated = await accounts.get_user("ann")
    assert updated is not None
    assert updated.roles == ("orders-clerk",)
    after = await ann.get("/admin/users")
    assert after.status_code == 200


async def test_USR_OK_05_an_administrator_sets_the_password_of_another(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/password", data={"name": "viv", "password": OTHER}
    )
    assert response.status_code == 303
    await logged_in(server, "viv", OTHER)


async def test_USR_OK_06_a_reset_ends_the_sessions_of_that_person(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    viv = await logged_in(server, "viv")
    assert (await viv.get("/account/tokens")).status_code == 200
    await root.post(
        "/admin/users/password", data={"name": "viv", "password": OTHER}
    )
    again = await viv.get("/account/tokens")
    assert again.status_code in (303, 401)


async def test_USR_OK_07_a_person_changes_their_own_password(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    other = await logged_in(server, "ann")
    response = await ann.post(
        "/account/password",
        data={"current": PASSWORD, "new": OTHER, "again": OTHER},
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("flash=changed")
    assert (await ann.get("/account/password")).status_code == 200
    assert (await other.get("/account/password")).status_code in (303, 401)
    await logged_in(server, "ann", OTHER)


async def test_USR_OK_08_an_unused_person_is_removed(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post("/admin/users/delete", data={"name": "viv"})
    assert response.status_code == 303
    names = [u.name for u in await accounts.users()]
    assert "viv" not in names


async def test_USR_OK_09_a_removed_person_is_logged_out_at_once(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    viv = await logged_in(server, "viv")
    assert (await viv.get("/account/tokens")).status_code == 200
    await root.post("/admin/users/delete", data={"name": "viv"})
    assert (await viv.get("/account/tokens")).status_code in (303, 401)


async def test_USR_OK_10_a_person_gives_a_role_within_their_own_rights(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    lim = await logged_in(server, "lim")
    response = await lim.post(
        "/admin/users/role", data={"name": "oli", "role": "orders-clerk"}
    )
    assert response.status_code == 303
    oli = await accounts.get_user("oli")
    assert oli is not None
    assert oli.roles == ("orders-clerk",)


# ----------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    "call",
    [
        ("get", "/admin/users", None),
        ("post", "/admin/users/add", {"name": "x", "role": "viewer"}),
        ("post", "/admin/users/role", {"name": "viv", "role": "editor"}),
        ("post", "/admin/users/password", {"name": "viv", "password": "x"}),
        ("post", "/admin/users/delete", {"name": "viv"}),
    ],
)
async def test_USR_NO_01_without_manage_users_every_page_is_403(
    server: Callable[..., Any],
    accounts: Accounts,
    call: tuple[str, str, dict[str, str] | None],
) -> None:
    method, path, data = call
    ed = await logged_in(server, "ed")
    response = await (
        ed.get(path) if method == "get" else ed.post(path, data=data)
    )
    assert response.status_code == 403
    page = words(response.text)
    assert "You need the right Manage users." in page
    assert "This is for people who manage users" in page
    viv = await accounts.get_user("viv")
    assert viv is not None
    assert viv.roles == ("viewer",)


async def test_USR_NO_02_a_name_in_use_is_refused(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/add",
        data={"name": "ann", "role": "viewer", "password": OTHER},
    )
    assert response.status_code == 400
    page = words(response.text)
    assert "the user 'ann' already exists" in page
    assert "Remove it first, or change its role or password." in page


async def test_USR_NO_03_a_bad_name_is_refused(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/add",
        data={"name": "bad name!", "role": "viewer", "password": OTHER},
    )
    assert response.status_code == 400
    page = words(response.text)
    assert "'bad name!' is not a usable user name" in page


async def test_USR_NO_04_an_unknown_role_is_refused(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/add",
        data={"name": "zed", "role": "nosuch", "password": OTHER},
    )
    assert response.status_code == 400
    assert "there is no role 'nosuch'" in words(response.text)


async def test_USR_NO_05_a_weak_password_is_refused(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/password", data={"name": "viv", "password": "short"}
    )
    assert response.status_code == 400
    assert "a password must have at least 10 characters" in words(
        response.text
    )
    assert await accounts.check_password("viv", PASSWORD)


async def test_USR_NO_06_a_role_above_the_rights_of_the_giver(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    lim = await logged_in(server, "lim")
    response = await lim.post(
        "/admin/users/role", data={"name": "viv", "role": "admin"}
    )
    assert response.status_code == 400
    assert (
        "you cannot give or change rights that you do not hold yourself"
        in words(response.text)
    )
    viv = await accounts.get_user("viv")
    assert viv is not None
    assert viv.roles == ("viewer",)
    response = await lim.post(
        "/admin/users/add",
        data={"name": "zed", "role": "admin", "password": OTHER},
    )
    assert response.status_code == 400


async def test_USR_NO_07_a_person_above_the_giver_is_not_touched(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    lim = await logged_in(server, "lim")
    for path, data in (
        ("/admin/users/role", {"name": "root", "role": "viewer"}),
        ("/admin/users/password", {"name": "root", "password": OTHER}),
        ("/admin/users/delete", {"name": "root"}),
    ):
        response = await lim.post(path, data=data)
        assert response.status_code == 400, path
        assert "you cannot give or change rights that you do not hold" in (
            words(response.text)
        )
    root = await accounts.get_user("root")
    assert root is not None
    assert root.roles == ("admin",)
    assert await accounts.check_password("root", PASSWORD)


async def test_USR_NO_08_the_direct_notebook_needs_a_holder(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    mgr = await logged_in(server, "mgr")
    response = await mgr.post(
        "/admin/users/role", data={"name": "viv", "role": "nb-admin"}
    )
    assert response.status_code == 400
    viv = await accounts.get_user("viv")
    assert viv is not None
    assert viv.roles == ("viewer",)


async def test_USR_NO_09_nobody_removes_themselves(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post("/admin/users/delete", data={"name": "root"})
    assert response.status_code == 400
    assert "you cannot remove yourself" in words(response.text)
    assert "root" in [u.name for u in await accounts.users()]


async def test_nobody_removes_themselves_by_another_spelling_of_the_name(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post("/admin/users/delete", data={"name": "ROOT"})
    assert response.status_code == 400
    assert "you cannot remove yourself" in words(response.text)
    assert "root" in [u.name for u in await accounts.users()]


async def _person_with_a_lost_role(accounts: Accounts) -> None:
    temp = AccessRole(
        name="temp",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ},
    )
    await accounts.create_role(temp)
    await accounts.create_user("ghost", [temp.name], password=PASSWORD)
    await accounts._models.role.get_pymongo_collection().delete_many(
        {"name": "temp"}
    )


async def test_a_person_with_a_lost_role_is_not_reset_by_a_giver_of_less_than_everything(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    await _person_with_a_lost_role(accounts)
    lim = await logged_in(server, "lim")
    response = await lim.post(
        "/admin/users/password", data={"name": "ghost", "password": OTHER}
    )
    assert response.status_code == 400
    assert "you cannot give or change rights that you do not hold" in (
        words(response.text)
    )
    assert await accounts.check_password("ghost", PASSWORD)


async def test_a_person_who_holds_everything_can_still_reset_the_password_of_a_lost_role(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    await _person_with_a_lost_role(accounts)
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/password", data={"name": "ghost", "password": OTHER}
    )
    assert response.status_code == 303
    assert await accounts.check_password("ghost", OTHER)


async def test_the_users_page_does_not_change_the_own_password(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/password", data={"name": "root", "password": OTHER}
    )
    assert response.status_code == 400
    assert "/account/password" in response.text
    assert await accounts.check_password("root", PASSWORD)


async def test_USR_NO_10_the_last_administrator_stays(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.delete_user("mgr")
    assert await accounts.admin_count() == 1
    mgr_free = await logged_in(server, "root")
    response = await mgr_free.post(
        "/admin/users/role", data={"name": "root", "role": "viewer"}
    )
    assert response.status_code == 400
    assert "this is the last administrator" in words(response.text)
    root = await accounts.get_user("root")
    assert root is not None
    assert root.roles == ("admin",)


async def test_USR_NO_11_a_wrong_current_password_is_refused(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/password",
        data={"current": "not the one", "new": OTHER, "again": OTHER},
    )
    assert response.status_code == 400
    assert "The current password is wrong." in words(response.text)


async def test_USR_NO_12_two_new_passwords_must_match(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/account/password",
        data={"current": PASSWORD, "new": OTHER, "again": "different one!"},
    )
    assert response.status_code == 400
    assert "The two new passwords are not the same." in words(response.text)


async def test_USR_NO_13_many_wrong_current_passwords_make_the_person_wait(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    last: httpx2.Response | None = None
    for _ in range(8):
        last = await ann.post(
            "/account/password",
            data={"current": "nope nope nope", "new": OTHER, "again": OTHER},
        )
    assert last is not None
    assert last.status_code == 429
    assert int(last.headers["retry-after"]) > 0
    assert "Too many wrong attempts." in words(last.text)


async def test_USR_NO_14_many_wrong_logins_lock_the_name(
    server: Callable[..., Any],
) -> None:
    client = await server()
    last: httpx2.Response | None = None
    for _ in range(8):
        last = await client.post(
            "/login",
            data={"username": "viv", "password": "wrong wrong wrong"},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
    assert last is not None
    assert last.status_code == 429
    assert "retry-after" in last.headers


async def test_USR_NO_15_a_post_without_the_csrf_token_is_refused(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    root.headers.pop("x-csrf-token")
    response = await root.post("/admin/users/delete", data={"name": "viv"})
    assert response.status_code == 403


async def test_USR_NO_16_a_person_whose_role_is_wider_is_not_changed(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    lim = await logged_in(server, "lim")
    response = await lim.post(
        "/admin/users/role", data={"name": "viv", "role": "orders-reader"}
    )
    assert response.status_code == 400
    assert "you cannot give or change rights that you do not hold" in (
        words(response.text)
    )
    viv = await accounts.get_user("viv")
    assert viv is not None
    assert viv.roles == ("viewer",)


async def test_USR_NO_17_a_blank_password_is_refused(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/password", data={"name": "viv", "password": ""}
    )
    assert response.status_code == 400
    assert "a password must not be blank" in words(response.text)


async def test_USR_OK_11_names_do_not_depend_on_case(
    server: Callable[..., Any],
) -> None:
    await logged_in(server, "ANN")
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/users/add",
        data={"name": "Ann", "role": "viewer", "password": OTHER},
    )
    assert response.status_code == 400
    assert "the user 'Ann' already exists" in words(response.text)


async def test_USR_OK_12_the_tokens_go_with_the_person(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.create_token("viv", "laptop")
    assert [t.name for t in await accounts.tokens("viv")] == ["laptop"]
    root = await logged_in(server, "root")
    await root.post("/admin/users/delete", data={"name": "viv"})
    viewer = await accounts.get_role("viewer")
    await accounts.create_user("viv", [viewer.name], password=PASSWORD)
    assert await accounts.tokens("viv") == []


async def test_the_page_of_people_says_done_after_every_action(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    response = await root.post("/admin/users/delete", data={"name": "viv"})
    assert response.status_code == 303
    flash = words((await root.get(response.headers["location"])).text)
    assert "Done." in flash
    assert "Removed." not in flash
    assert "Deleted." not in flash
