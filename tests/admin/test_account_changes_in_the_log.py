"""Feature tests: every change of people, roles, passwords and tokens of others is in the edit log (BEANI-1286)."""

from __future__ import annotations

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
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.process import REPOSITORY
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
NEW_PASSWORD = "another long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)

SUPPORT = AccessRole(
    name="support",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Name("orders"),),
    rights={Right.READ, Right.QUERY},
)
HELPER = AccessRole(
    name="helper",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ},
)
FRONT_DESK = AccessRole(
    name="front-desk",
    mode=Mode.NO_DELETE,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY, Right.EDIT},
)


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    for role in (SUPPORT, HELPER, FRONT_DESK):
        await found.create_role(role)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("desk", [FRONT_DESK.name], password=PASSWORD)
    await found.create_user("ann", [SUPPORT.name], password=PASSWORD)
    return found


@pytest.fixture
async def root_id(accounts: Accounts) -> str:
    return str((await accounts.get_user("root")).id)


@pytest.fixture
async def visit(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    apps: dict[str, Any] = {}
    async with AsyncExitStack() as stack:

        async def person(
            name: str, config: AdminConfig = CONFIG
        ) -> AdminClient:
            if "app" not in apps:
                made = await make_client(config, signed_in=False)
                apps["app"] = made.app
            client = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=apps["app"]),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                )
            )
            client.app = apps["app"]
            done = await client.post(
                "/login",
                data={"username": name, "password": PASSWORD},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert done.status_code == 303
            page = await client.get("/")
            client.headers["x-csrf-token"] = csrf_from_html(page.text)
            return client

        yield person


async def _log(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [
        entry
        async for entry in db[journal_collection(SERVICE_COLLECTION)].find(
            {"security": True}
        )
    ]


async def _new_entries(
    db: AsyncDatabase[Any], before: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    seen = {entry["_id"] for entry in before}
    return [entry for entry in await _log(db) if entry["_id"] not in seen]


async def test_adding_a_person_is_one_closed_entry_of_the_actor(
    root_id: str, visit: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    root = await visit("root")
    before = await _log(scratch_db)
    for path in ("/admin/users", "/admin/roles", "/admin/tokens"):
        assert (await root.get(path)).status_code == 200
    assert await _new_entries(scratch_db, before) == [], "looking is no change"
    twice = await root.post(
        "/admin/users/add",
        data={"name": "ann", "password": PASSWORD, "role": "support"},
    )
    assert twice.status_code == 400
    unknown = await root.post(
        "/admin/tokens/revoke", data={"user": "ann", "name": "nothing"}
    )
    assert unknown.status_code == 400
    assert [
        entry
        for entry in await _new_entries(scratch_db, before)
        if entry["status"] == "done"
    ] == [], "a change that failed is no done entry"
    done = await root.post(
        "/admin/users/add",
        data={"name": "newbie", "password": PASSWORD, "role": "support"},
    )
    assert done.status_code == 303
    [entry] = [
        e
        for e in await _new_entries(scratch_db, before)
        if e["status"] == "done"
    ]
    assert entry["user"] == root_id
    assert "newbie" in repr(entry["detail"])
    assert PASSWORD not in repr(entry)


async def test_every_refused_change_leaves_failed_entries_only(
    root_id: str, visit: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    """A refused change is closed as failed, whichever error refused it, and
    is one entry: the action that was asked. The last case holds the notebook
    right too (the administrator does), and its right is no entry of a change
    that the rule refused."""
    root = await visit("root")
    for path, data, entries in (
        (
            "/admin/users/add",
            {"name": "ann", "password": PASSWORD, "role": "support"},
            1,
        ),
        ("/admin/tokens/revoke", {"user": "ann", "name": "nothing"}, 1),
        ("/admin/users/role", {"name": "root", "role": "support"}, 1),
    ):
        before = await _log(scratch_db)
        refused = await root.post(path, data=data)
        assert refused.status_code == 400, path
        made = await _new_entries(scratch_db, before)
        assert len(made) == entries, path
        assert {entry["status"] for entry in made} == {"failed"}, path
        assert {entry["user"] for entry in made} == {root_id}, path


async def test_changing_the_roles_of_a_person_is_an_entry_naming_them(
    root_id: str,
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    root = await visit("root")
    before = await _log(scratch_db)
    done = await root.post(
        "/admin/users/role", data={"name": "ann", "role": "helper"}
    )
    assert done.status_code == 303
    assert (await accounts.get_user("ann")).roles == ("helper",)
    [entry] = await _new_entries(scratch_db, before)
    assert entry["user"] == root_id
    assert entry["status"] == "done"
    assert "ann" in repr(entry["detail"])
    assert "helper" in repr(entry["detail"])


async def test_setting_the_password_of_another_is_an_entry_without_the_password(
    root_id: str, visit: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    desk = await visit("desk")
    before = await _log(scratch_db)
    refused = await desk.post(
        "/admin/users/password",
        data={"name": "ann", "password": NEW_PASSWORD},
    )
    assert refused.status_code == 403
    assert await _new_entries(scratch_db, before) == [], (
        "a refusal is no change"
    )
    root = await visit("root")
    done = await root.post(
        "/admin/users/password",
        data={"name": "ann", "password": NEW_PASSWORD},
    )
    assert done.status_code == 303
    [entry] = await _new_entries(scratch_db, before)
    assert entry["user"] == root_id
    assert entry["status"] == "done"
    assert "ann" in repr(entry["detail"])
    assert NEW_PASSWORD not in repr(entry)
    assert PASSWORD not in repr(entry)
    # the change is real: the new password opens the account, the old not
    for password, status in ((NEW_PASSWORD, 303), (PASSWORD, 401)):
        app = root.app
        async with AdminClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Host": LOCALHOST},
        ) as other:
            tried = await other.post(
                "/login",
                data={"username": "ann", "password": password},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
        assert (tried.status_code == 303) is (status == 303), password


async def test_removing_a_person_is_an_entry_naming_them(
    root_id: str,
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    root = await visit("root")
    before = await _log(scratch_db)
    done = await root.post("/admin/users/delete", data={"name": "ann"})
    assert done.status_code == 303
    assert "ann" not in [u.name for u in await accounts.users()]
    [entry] = await _new_entries(scratch_db, before)
    assert entry["user"] == root_id
    assert entry["status"] == "done"
    assert "ann" in repr(entry["detail"])


async def test_revoking_the_token_of_another_is_an_entry_without_the_secret(
    root_id: str,
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    secret, _ = await accounts.create_token("ann", "laptop")
    root = await visit("root")
    before = await _log(scratch_db)
    done = await root.post(
        "/admin/tokens/revoke", data={"user": "ann", "name": "laptop"}
    )
    assert done.status_code == 303
    assert await accounts.tokens("ann") == []
    [entry] = await _new_entries(scratch_db, before)
    assert entry["user"] == root_id
    assert entry["status"] == "done"
    assert "ann" in repr(entry["detail"])
    assert "laptop" in repr(entry["detail"])
    assert secret not in repr(entry)


async def test_a_role_changed_only_in_its_admin_rights_is_an_entry(
    root_id: str,
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    root = await visit("root")
    plain = {
        "name": "keepers",
        "mode": "read-only",
        "collections": "all",
        "all": ["READ"],
    }
    assert (await root.post("/admin/roles/add", data=plain)).status_code == 303
    before = await _log(scratch_db)
    done = await root.post(
        "/admin/roles/add",
        data={**plain, "replace": "1", "extra": ["MANAGE_USERS"]},
    )
    assert done.status_code == 303
    assert Right.MANAGE_USERS in (await accounts.get_role("keepers")).rights
    [entry] = await _new_entries(scratch_db, before)
    assert entry["user"] == root_id
    assert entry["status"] == "done"
    assert "keepers" in repr(entry["detail"])
    assert Right.MANAGE_USERS.value in repr(entry["detail"])
    again = await root.post(
        "/admin/roles/add",
        data={**plain, "replace": "1", "extra": ["MANAGE_USERS"]},
    )
    assert again.status_code == 303
    assert len(await _new_entries(scratch_db, before)) == 1, (
        "no change, no entry"
    )


async def test_a_role_changed_only_in_for_tokens_is_an_entry(
    root_id: str,
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    root = await visit("root")
    plain = {
        "name": "keepers",
        "mode": "read-only",
        "collections": "all",
        "all": ["READ"],
    }
    assert (await root.post("/admin/roles/add", data=plain)).status_code == 303
    before = await _log(scratch_db)
    done = await root.post(
        "/admin/roles/add", data={**plain, "replace": "1", "for_tokens": "on"}
    )
    assert done.status_code == 303
    assert (await accounts.get_role("keepers")).for_tokens is True
    [entry] = await _new_entries(scratch_db, before)
    assert entry["user"] == root_id
    assert entry["status"] == "done"
    assert "keepers" in repr(entry["detail"])
    again = await root.post(
        "/admin/roles/add", data={**plain, "replace": "1", "for_tokens": "on"}
    )
    assert again.status_code == 303
    assert len(await _new_entries(scratch_db, before)) == 1, (
        "no change, no entry"
    )


async def test_one_save_of_a_role_is_one_entry_for_each_changed_verb(
    root_id: str,
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    root = await visit("root")
    plain = {
        "name": "keepers",
        "mode": "read-only",
        "collections": "all",
        "all": ["READ"],
    }
    assert (await root.post("/admin/roles/add", data=plain)).status_code == 303
    before = await _log(scratch_db)
    changed = {
        **plain,
        "replace": "1",
        "mode": "full",
        "all": ["READ", "QUERY"],
        "for_tokens": "on",
        "extra": ["MANAGE_USERS"],
    }
    assert (
        await root.post("/admin/roles/add", data=changed)
    ).status_code == 303
    role = await accounts.get_role("keepers")
    assert role.for_tokens is True
    made = {e["action"]: e for e in await _new_entries(scratch_db, before)}
    assert set(made) == {"role_rights", "role_extras", "role_for_tokens"}
    for entry in made.values():
        assert entry["status"] == "done"
        assert entry["user"] == root_id
        assert entry["detail"]["target"] == "keepers"
    assert made["role_extras"]["detail"]["before"] == []
    assert made["role_extras"]["detail"]["after"] == [Right.MANAGE_USERS.value]
    assert made["role_for_tokens"]["detail"]["before"] is False
    assert made["role_for_tokens"]["detail"]["after"] is True
    assert "QUERY" in repr(made["role_rights"]["detail"]["after"]).upper()


async def test_a_second_entry_that_cannot_be_written_leaves_no_entry_pending(
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    root = await visit("root")
    plain = {
        "name": "keepers",
        "mode": "read-only",
        "collections": "all",
        "all": ["READ"],
    }
    assert (await root.post("/admin/roles/add", data=plain)).status_code == 303
    before = await _log(scratch_db)
    # the log takes the first entry of a save and refuses the second
    await scratch_db.command(
        "collMod",
        journal_collection(SERVICE_COLLECTION),
        validator={"action": {"$nin": ["role_extras", "role_for_tokens"]}},
    )
    refused = await root.post(
        "/admin/roles/add",
        data={**plain, "replace": "1", "mode": "full", "for_tokens": "on"},
    )
    assert refused.status_code == 400
    assert REFUSED in unescape(refused.text)
    made = await _new_entries(scratch_db, before)
    assert made
    assert {entry["status"] for entry in made} == {"failed"}
    assert (await accounts.get_role("keepers")).for_tokens is False


async def test_a_role_the_store_would_refuse_writes_no_entry_and_changes_nothing(
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    root = await visit("root")
    before = await _log(scratch_db)
    refused = await root.post(
        "/admin/roles/add",
        data={
            "name": "x" * 200,
            "mode": "read-only",
            "collections": "all",
            "all": ["READ"],
        },
    )
    assert refused.status_code == 400
    assert await _new_entries(scratch_db, before) == []
    assert "x" * 200 not in {role.name for role in await accounts.roles()}


async def test_removing_a_role_is_an_entry_naming_it(
    root_id: str,
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    await accounts.create_role(
        AccessRole(
            name="temporary",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ},
        )
    )
    root = await visit("root")
    before = await _log(scratch_db)
    done = await root.post("/admin/roles/delete", data={"name": "temporary"})
    assert done.status_code == 303
    assert "temporary" not in {r.name for r in await accounts.roles()}
    [entry] = await _new_entries(scratch_db, before)
    assert entry["user"] == root_id
    assert entry["status"] == "done"
    assert "temporary" in repr(entry["detail"])


async def test_each_change_is_one_new_entry_naming_its_target(
    root_id: str,
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    await accounts.create_token("ann", "laptop")
    await accounts.create_role(
        AccessRole(
            name="temporary",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ},
        )
    )
    root = await visit("root")
    plain = {"mode": "read-only", "collections": "all", "all": ["READ"]}
    for role in ("keepers", "tokenful"):
        form = {"name": role, **plain}
        assert (
            await root.post("/admin/roles/add", data=form)
        ).status_code == 303
    steps: list[tuple[str, dict[str, Any], str, str]] = [
        (
            "/admin/users/add",
            {"name": "n1", "role": "support"},
            "user_add",
            "n1",
        ),
        (
            "/admin/users/role",
            {"name": "n1", "role": "helper"},
            "user_roles",
            "n1",
        ),
        (
            "/admin/users/password",
            {"name": "n1", "password": NEW_PASSWORD},
            "user_password",
            "n1",
        ),
        ("/admin/users/delete", {"name": "n1"}, "user_delete", "n1"),
        (
            "/admin/tokens/revoke",
            {"user": "ann", "name": "laptop"},
            "token_revoke",
            "ann",
        ),
        (
            "/admin/roles/add",
            {"name": "keepers", **plain, "replace": "1", "extra": ["MANAGE_USERS"]},
            "role_extras",
            "keepers",
        ),
        (
            "/admin/roles/add",
            {"name": "tokenful", **plain, "replace": "1", "for_tokens": "on"},
            "role_for_tokens",
            "tokenful",
        ),
        (
            "/admin/roles/delete",
            {"name": "temporary"},
            "role_delete",
            "temporary",
        ),
    ]
    for path, data, action, target in steps:
        before = await _log(scratch_db)
        done = await root.post(path, data=data)
        assert done.status_code == 303, path
        [entry] = await _new_entries(scratch_db, before)
        assert entry["action"] == action, path
        assert entry["status"] == "done", path
        assert entry["user"] == root_id, path
        assert entry["detail"]["target"] == target, path
        assert NEW_PASSWORD not in repr(entry)
        assert PASSWORD not in repr(entry)


REFUSED = "so nothing was changed"


async def _logs_in(app: Any, name: str, password: str) -> bool:
    async with AdminClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Host": LOCALHOST},
    ) as other:
        tried = await other.post(
            "/login",
            data={"username": name, "password": password},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
    return tried.status_code == 303


async def _every_account_route_is_refused(
    root: AdminClient,
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
    hint: str,
) -> None:
    await accounts.create_token("ann", "laptop")
    plain = {"mode": "read-only", "collections": "all", "all": ["READ"]}
    attempts = [
        ("/admin/users/add", {"name": "newbie", "role": "support"}),
        ("/admin/users/role", {"name": "ann", "role": "helper"}),
        ("/admin/users/password", {"name": "ann", "password": NEW_PASSWORD}),
        ("/admin/users/delete", {"name": "ann"}),
        ("/admin/tokens/revoke", {"user": "ann", "name": "laptop"}),
        (
            "/admin/roles/add",
            {"name": "keepers", **plain, "extra": ["MANAGE_USERS"]},
        ),
        ("/admin/roles/add", {"name": "keepers", **plain, "for_tokens": "on"}),
        ("/admin/roles/delete", {"name": "helper"}),
    ]
    for path, data in attempts:
        answer = await root.post(path, data=data)
        assert answer.status_code == 400, path
        assert REFUSED in unescape(answer.text), path
        assert hint in unescape(answer.text), path
    # nothing changed
    assert "newbie" not in [u.name for u in await accounts.users()]
    assert (await accounts.get_user("ann")).roles == ("support",)
    assert await _logs_in(root.app, "ann", PASSWORD)
    assert not await _logs_in(root.app, "ann", NEW_PASSWORD)
    assert [t.name for t in await accounts.tokens("ann")] == ["laptop"]
    assert "keepers" not in {r.name for r in await accounts.roles()}
    assert "helper" in {r.name for r in await accounts.roles()}
    assert [e for e in await _log(scratch_db) if e["status"] == "done"] == []


async def test_without_a_writable_edit_log_the_change_is_refused(
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    root = await visit("root")
    # the log cannot be written; everything else of the service stays writable
    validator = {"security": {"$ne": True}}
    journal = journal_collection(SERVICE_COLLECTION)
    if journal in await scratch_db.list_collection_names():
        await scratch_db.command("collMod", journal, validator=validator)
    else:
        await scratch_db.create_collection(journal, validator=validator)
    await _every_account_route_is_refused(
        root,
        scratch_db,
        accounts,
        "Fix the edit log (see the text), then try again.",
    )


async def test_with_the_history_switched_off_the_change_is_refused(
    visit: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    accounts: Accounts,
) -> None:
    off = CONFIG.model_copy(update={"history": False})
    root = await visit("root", off)
    await _every_account_route_is_refused(
        root,
        scratch_db,
        accounts,
        "Turn the history on: AdminConfig(history=True), or history = true "
        "at the top of the config file.",
    )


def test_the_docs_list_every_action_an_account_change_writes() -> None:
    page = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    lines = page.splitlines()
    start = next(
        idx
        for idx, text in enumerate(lines)
        if text.startswith("- Every change to people, roles, and tokens")
    )
    block = "\n".join(lines[start : start + 5])
    for action in (
        "user_add",
        "user_roles",
        "user_password",
        "user_delete",
        "token_revoke",
        "role_delete",
        "role_rights",
        "role_collections",
        "role_extras",
        "role_for_tokens",
    ):
        assert f"`{action}`" in block, action
    assert "AdminConfig(history=False)" in block
    assert "every account change in the panel is refused" in block
    mcp = (REPOSITORY / "docs" / "batteries" / "mcp-server.md").read_text(
        encoding="utf-8"
    )
    assert "refuses every change of people, roles and tokens" in mcp
