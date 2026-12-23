"""Feature tests for the direct-notebook right: who holds it, who may grant it, pages, and edit log."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from markupsafe import escape as html_escape
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.notebook import _right as right
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._account_pages import same_account
from beanie.platform.admin._app import notebook_right_check
from beanie.platform.admin._notebook_setup import _log_direct_holders
from beanie.platform.admin._notebooks import Notebook, Notebooks, Result
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    keep_edit_log_in_database,
    person_id,
)
from tests.support.database import dsn_with_database, init_on, server_dsn
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=True,
    notebook=NotebookMode.CONTAINER,
    notebook_image="own",
    notebook_runner="http://runner.invalid",
    notebook_runner_token="r" * 40,
    notebook_gateway_token="g" * 40,
    notebook_gateway=f"{LOCALHOST}:{closed_port()}",
    notebook_logins={"analysts": False},
)


class Pet(Document):
    name: str
    legs: int = 4

    class Settings:
        name = "pets"


@pytest.fixture
async def options(scratch_db: AsyncDatabase[Any]) -> dict[str, Any]:
    await init_on(scratch_db, Pet)
    return {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [Pet],
    }


@pytest.fixture
async def people(scratch_db: AsyncDatabase[Any]) -> Accounts:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    direct = AccessRole(
        name="direct",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.DELETE,
            Right.MANAGE_USERS,
            Right.NOTEBOOK,
        },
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
    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
    )
    for role in (direct, manager, editor):
        await accounts.create_role(role)
    await accounts.create_user(
        "holder", [ADMINISTRATOR.name], password=PASSWORD
    )
    await accounts.create_user("boss", [manager.name], password=PASSWORD)
    await accounts.create_user("ed", [editor.name], password=PASSWORD)
    await accounts.create_user("other", [direct.name], password=PASSWORD)
    return accounts


@pytest.fixture
async def visit(
    make_client: Callable[..., Any],
    options: dict[str, Any],
    people: Accounts,
) -> AsyncIterator[Callable[..., Any]]:
    apps: dict[str, Any] = {}
    opened: list[AdminClient] = []

    async def person(
        name: str, config: AdminConfig | None = None
    ) -> AdminClient:
        if "app" not in apps:
            cfg = (
                config
                if config is not None
                else CONFIG.model_copy(
                    update={"notebook_gateway": f"{LOCALHOST}:{closed_port()}"}
                )
            )
            made = await make_client(cfg, signed_in=False, **options)
            apps["app"] = made.app
        client = AdminClient(
            transport=httpx2.ASGITransport(app=apps["app"]),
            base_url="https://testserver",
            headers={"Host": LOCALHOST},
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
        opened.append(client)
        return client

    yield person
    for client in opened:
        await client.aclose()


async def _entries(
    db: AsyncDatabase[Any], action: str
) -> list[dict[str, Any]]:
    return [
        entry
        async for entry in db[journal_collection(SERVICE_COLLECTION)].find(
            {"security": True, "action": action}
        )
    ]


def test_the_right_lives_in_the_reserved_namespace() -> None:
    assert Right.NOTEBOOK.value == "$tools:notebook-direct"


async def test_a_holder_opens_the_notebook_and_sees_the_link(
    visit: Callable[..., Any],
) -> None:
    client = await visit("holder")
    assert 'href="/notebook"' in (await client.get("/")).text
    page = await client.get("/notebook")
    assert page.status_code in (200, 303)


@pytest.mark.parametrize("name", ["boss", "ed"])
async def test_an_administrator_or_editor_without_it_gets_403_and_no_link(
    visit: Callable[..., Any], name: str
) -> None:
    client = await visit(name)
    assert 'href="/notebook"' not in (await client.get("/")).text
    page = await client.get("/notebook")
    assert page.status_code == 403
    assert "direct database access" in page.text
    assert (await client.post("/notebook")).status_code == 403


async def _save_role(
    client: httpx2.AsyncClient, name: str, *, tick: bool, **fields: Any
) -> httpx2.Response:
    data: dict[str, Any] = {
        "name": name,
        "mode": "read-only",
        "collections": "all",
        "all": ["READ"],
        **fields,
    }
    if tick:
        data["notebook"] = "on"
        data.setdefault("notebook_login", "analysts")
    return await client.post("/admin/roles/add", data=data)


async def test_a_holder_gives_it_to_a_role_and_the_grant_is_in_the_log(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("holder")
    done = await _save_role(client, "analysts", tick=True)
    assert done.status_code == 303
    assert Right.NOTEBOOK in (await people.get_role("analysts")).rights
    [entry] = await _entries(scratch_db, "grant")
    assert entry["user"] == await person_id(client, "holder")
    assert entry["status"] == "done"
    assert entry["detail"] == {
        "right": Right.NOTEBOOK.value,
        "kind": "role",
        "target": "analysts",
    }
    assert right.WARNING not in repr(entry)


async def test_an_administrator_who_does_not_hold_it_cannot_give_it(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("boss")
    done = await _save_role(client, "sneaky", tick=True)
    assert done.status_code == 403
    assert "sneaky" not in {r.name for r in await people.roles()}
    assert await _entries(scratch_db, "grant") == []


async def test_saving_a_role_that_already_holds_it_changes_nothing_in_the_log(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    await people.create_role(
        AccessRole(
            name="peer",
            mode=Mode.FULL,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="analysts",
        )
    )
    client = await visit("holder")
    done = await _save_role(client, "peer", tick=True, replace="1")
    assert done.status_code == 303
    assert Right.NOTEBOOK in (await people.get_role("peer")).rights
    assert await _entries(scratch_db, "grant") == []


async def test_a_person_without_it_cannot_move_themselves_into_a_role_with_it(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("boss")
    done = await client.post(
        "/admin/users/role", data={"name": "boss", "role": "direct"}
    )
    assert done.status_code == 400
    assert html_escape(right.NOT_A_HOLDER) in done.text
    assert (await people.get_user("boss")).roles == ("manager",)
    assert await _entries(scratch_db, "grant") == []


async def test_taking_a_user_out_of_such_a_role_is_a_revoke_in_the_log(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("holder")
    done = await client.post(
        "/admin/users/role", data={"name": "other", "role": "editor"}
    )
    assert done.status_code == 303
    [entry] = await _entries(scratch_db, "revoke")
    assert entry["detail"]["target"] == "other"


async def test_a_user_page_move_into_a_role_that_holds_it_is_a_grant(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("holder")
    done = await client.post(
        "/admin/users/role", data={"name": "ed", "role": "direct"}
    )
    assert done.status_code == 303
    [entry] = await _entries(scratch_db, "grant")
    assert entry["detail"]["kind"] == "user"
    assert entry["detail"]["target"] == "ed"


@pytest.fixture
async def almost(people: Accounts) -> None:
    role = AccessRole(
        name="almost",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.DELETE,
            Right.MANAGE_USERS,
            Right.APPROVE_ACCOUNTS,
        },
    )
    await people.create_role(role)
    await people.create_user("near", [role.name], password=PASSWORD)


async def test_a_person_without_it_cannot_move_someone_into_a_role_with_it(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
    almost: None,
) -> None:
    client = await visit("near")
    done = await client.post(
        "/admin/users/role", data={"name": "ed", "role": "direct"}
    )
    assert done.status_code == 400
    assert html_escape(right.NOT_A_HOLDER) in done.text
    assert (await people.get_user("ed")).roles == ("editor",)
    assert await _entries(scratch_db, "grant") == []


async def test_a_person_without_it_cannot_add_a_user_in_a_role_with_it(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
    almost: None,
) -> None:
    client = await visit("near")
    done = await client.post(
        "/admin/users/add",
        data={"name": "fresh", "password": PASSWORD, "role": "direct"},
    )
    assert done.status_code == 400
    assert html_escape(right.NOT_A_HOLDER) in done.text
    assert "fresh" not in {u.name for u in await people.users()}
    assert await _entries(scratch_db, "grant") == []


async def test_a_holder_adding_a_user_in_a_role_with_it_writes_both_entries(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("holder")
    done = await client.post(
        "/admin/users/add",
        data={"name": "fresh", "password": PASSWORD, "role": "direct"},
    )
    assert done.status_code == 303
    assert "fresh" in {u.name for u in await people.users()}
    [grant] = await _entries(scratch_db, "grant")
    assert grant["detail"]["target"] == "fresh"
    [added] = await _entries(scratch_db, "user_add")
    assert added["status"] == "done"


async def test_removing_a_role_that_holds_it_is_a_revoke_in_the_log(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("holder")
    await _save_role(client, "temp", tick=True)
    gone = await client.post("/admin/roles/delete", data={"name": "temp"})
    assert gone.status_code == 303
    [entry] = await _entries(scratch_db, "revoke")
    assert entry["detail"]["target"] == "temp"


async def test_removing_a_user_who_holds_it_is_a_revoke_in_the_log(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("holder")
    gone = await client.post("/admin/users/delete", data={"name": "other"})
    assert gone.status_code == 303
    [entry] = await _entries(scratch_db, "revoke")
    assert entry["status"] == "done"
    assert entry["user"] == await person_id(client, "holder")
    assert entry["detail"] == {
        "right": Right.NOTEBOOK.value,
        "kind": "user",
        "target": "other",
    }
    [removed] = await _entries(scratch_db, "user_delete")
    assert removed["status"] == "done"
    assert removed["detail"]["target"] == "other"


async def test_removing_an_administrator_user_is_a_revoke_in_the_log(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    await people.create_user(
        "peer_admin", [ADMINISTRATOR.name], password=PASSWORD
    )
    client = await visit("holder")
    gone = await client.post(
        "/admin/users/delete", data={"name": "peer_admin"}
    )
    assert gone.status_code == 303
    [entry] = await _entries(scratch_db, "revoke")
    assert entry["status"] == "done"
    assert entry["user"] == await person_id(client, "holder")
    assert entry["detail"] == {
        "right": Right.NOTEBOOK.value,
        "kind": "user",
        "target": "peer_admin",
    }
    [removed] = await _entries(scratch_db, "user_delete")
    assert removed["status"] == "done"
    assert removed["detail"]["target"] == "peer_admin"


async def test_removing_a_user_without_it_writes_no_revoke_in_the_log(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("holder")
    gone = await client.post("/admin/users/delete", data={"name": "ed"})
    assert gone.status_code == 303
    assert await _entries(scratch_db, "revoke") == []
    [removed] = await _entries(scratch_db, "user_delete")
    assert removed["status"] == "done"
    assert removed["detail"]["target"] == "ed"


async def test_deleting_a_notebook_user_whose_revoke_cannot_be_logged_is_refused(
    visit: Callable[..., Any],
    people: Accounts,
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    client = await visit("holder")
    await refuse_edit_log("revoke")
    done = await client.post("/admin/users/delete", data={"name": "other"})
    assert done.status_code == 400
    assert "the edit log cannot be written" in done.text
    assert "other" in {u.name for u in await people.users()}


async def test_failed_delete_of_notebook_user_leaves_no_done_revoke(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    client = await visit("holder")
    await refuse_edit_log("user_delete")
    done = await client.post("/admin/users/delete", data={"name": "other"})
    assert done.status_code == 400
    assert "the edit log cannot be written" in done.text
    assert "other" in {u.name for u in await people.users()}
    # the entry of the action asked comes first and is refused: the revoke is
    # never written
    assert await _entries(scratch_db, "revoke") == []


async def test_a_grant_that_cannot_be_logged_is_not_made(
    visit: Callable[..., Any],
    people: Accounts,
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    client = await visit("holder")
    await refuse_edit_log("grant")
    done = await _save_role(client, "unlogged", tick=True)
    assert done.status_code == 400
    assert "unlogged" not in {r.name for r in await people.roles()}


async def test_the_form_shows_the_warning_before_the_save(
    visit: Callable[..., Any],
) -> None:
    client = await visit("holder")
    page = await client.get("/admin/roles/new")
    assert html_escape(right.WARNING) in page.text
    assert right.LABEL in page.text
    assert "disabled" not in page.text.split('name="notebook"')[1][:40]


async def test_a_person_who_cannot_give_it_is_not_shown_the_role_form(
    visit: Callable[..., Any],
) -> None:
    client = await visit("boss")
    page = await client.get("/admin/roles/new")
    assert page.status_code == 403
    assert 'name="notebook"' not in page.text


async def test_a_role_that_holds_it_shows_the_red_summary_and_the_tag(
    visit: Callable[..., Any], people: Accounts
) -> None:
    client = await visit("holder")
    page = await client.get("/admin/roles")
    assert html_escape(right.SUMMARY) in page.text
    assert right.TAG in page.text
    assert "This role limits" not in page.text
    assert "collections (allow" not in page.text
    assert "mode (read" not in page.text


async def test_a_narrow_role_gets_the_second_line_with_its_real_limits(
    visit: Callable[..., Any], people: Accounts
) -> None:
    client = await visit("holder")
    done = await _save_role(
        client,
        "narrow",
        tick=True,
        collections="selected",
        select_names="orders",
    )
    assert done.status_code == 303
    page = await client.get("/admin/roles")
    second = right.second_line(
        right.limits_of(await people.get_role("narrow"))
    )
    assert second is not None
    assert "collections (selected: orders)" in second
    assert "mode (read-only)" in second
    assert html_escape(second) in page.text


async def test_a_non_sensitive_role_shows_its_scope_in_the_list(
    visit: Callable[..., Any], people: Accounts
) -> None:
    await people.create_role(
        AccessRole(
            name="reader",
            mode=Mode.READ_ONLY,
            collections=Collections.NON_SENSITIVE,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="analysts",
        )
    )
    client = await visit("holder")
    page = await client.get("/admin/roles")
    assert "collections (non-sensitive only)" in page.text


def test_a_role_with_no_limit_has_no_second_line() -> None:
    full = AccessRole(
        name="r",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    assert right.limits_of(full) == []
    assert right.second_line([]) is None


async def test_the_form_says_so_when_the_server_has_no_direct_notebook(
    visit: Callable[..., Any],
) -> None:
    client = await visit(
        "holder", CONFIG.model_copy(update={"notebook": None})
    )
    page = await client.get("/admin/roles/new")
    assert html_escape(right.OFF) in page.text


async def test_the_start_log_names_who_holds_the_right(
    visit: Callable[..., Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="beanie.platform.admin"):
        client = await visit("holder")
        await _log_direct_holders(client.app.state.admin)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "direct notebook is on" in text
    assert "direct" in text
    assert "holder" in text
    assert "other" in text
    assert "boss" not in text


async def test_the_live_check_reads_the_role_now(
    visit: Callable[..., Any], people: Accounts
) -> None:
    client = await visit("holder")
    state = client.app.state.admin
    allowed = notebook_right_check(state, RunMode.SERVER)
    assert await allowed(await person_id(client, "holder")) is True
    assert await allowed(await person_id(client, "other")) is True
    assert await allowed(await person_id(client, "boss")) is False
    assert await allowed("0" * 24) is False
    await people.create_role(
        AccessRole(
            name="direct",
            mode=Mode.FULL,
            collections=Collections.ALL,
            rights={Right.READ, Right.MANAGE_USERS},
        ),
        replace=True,
    )
    assert await allowed(await person_id(client, "other")) is False
    assert await allowed(await person_id(client, "holder")) is True


async def test_the_local_owner_always_holds_the_right() -> None:
    allowed = notebook_right_check(SimpleNamespace(), RunMode.LOCAL)
    assert await allowed("local") is True


async def test_an_administrator_without_the_right_cannot_change_a_role_that_holds_it(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("boss")
    done = await _save_role(client, "direct", tick=False, admin="on")
    assert done.status_code == 403
    assert Right.NOTEBOOK in (await people.get_role("direct")).rights
    assert await _entries(scratch_db, "revoke") == []


async def test_the_same_administrator_cannot_give_it_either(
    visit: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("boss")
    done = await _save_role(client, "analysts", tick=True, admin="on")
    assert done.status_code == 403
    assert "analysts" not in {r.name for r in await people.roles()}
    assert await _entries(scratch_db, "grant") == []


async def test_the_same_account_is_found_by_looking_it_up_not_by_the_text(
    people: Accounts,
) -> None:
    for spelling in ("BOSS", " Boss ", "boss"):
        assert await same_account(people, spelling, "boss"), spelling
    assert not await same_account(people, "boss", "ed")
    assert not await same_account(people, "nobody", "boss")
    assert not await same_account(people, "boss", None)


async def test_fullwidth_and_circled_spellings_are_the_same_account(
    people: Accounts,
) -> None:
    spellings = (
        chr(0xFF42) + "oss",
        chr(0xFF22) + "OSS",
        chr(0x24D1) + "oss",
        chr(0x1D47) + "oss",
    )
    for spelling in spellings:
        assert await same_account(people, spelling, "boss"), spelling


async def test_a_person_without_it_cannot_reset_password_of_a_notebook_holder(
    visit: Callable[..., Any],
    people: Accounts,
) -> None:
    client = await visit("boss")
    done = await client.post(
        "/admin/users/password",
        data={"name": "other", "password": "attacker-chosen-password"},
    )
    assert done.status_code == 400
    assert html_escape(right.NOT_A_HOLDER) in done.text
    # The victim's password was not changed: attacker password fails, original works.
    probe = AdminClient(
        transport=httpx2.ASGITransport(app=client.app),
        base_url="https://testserver",
        headers={"Host": LOCALHOST},
    )
    try:
        bad_login = await probe.post(
            "/login",
            data={"username": "other", "password": "attacker-chosen-password"},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert bad_login.status_code != 303
        good_login = await probe.post(
            "/login",
            data={"username": "other", "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert good_login.status_code == 303
    finally:
        await probe.aclose()

    # Positive boundaries:
    # (1) boss (no Right.NOTEBOOK) CAN still reset a non-notebook user's password.
    ed_reset = await client.post(
        "/admin/users/password",
        data={"name": "ed", "password": "ed-new-long-password"},
    )
    assert ed_reset.status_code == 303
    # (2) holder (holds Right.NOTEBOOK) CAN reset a notebook holder's password.
    holder_client = await visit("holder")
    other_reset = await holder_client.post(
        "/admin/users/password",
        data={"name": "other", "password": "holder-set-password"},
    )
    assert other_reset.status_code == 303


async def test_a_person_without_it_cannot_swap_a_notebook_holder_to_another_notebook_role(
    visit: Callable[..., Any],
    people: Accounts,
) -> None:
    other_nb = AccessRole(
        name="direct_two",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.DELETE,
            Right.NOTEBOOK,
        },
        notebook_login="analysts",
    )
    await people.create_role(other_nb)
    client = await visit("boss")
    done = await client.post(
        "/admin/users/role",
        data={"name": "other", "role": "direct_two"},
    )
    assert done.status_code == 400
    assert html_escape(right.NOT_A_HOLDER) in done.text
    assert (await people.get_user("other")).roles == ("direct",)


async def test_a_person_without_it_cannot_change_roles_of_a_notebook_holder_at_all(
    visit: Callable[..., Any],
    people: Accounts,
) -> None:
    client = await visit("boss")
    done = await client.post(
        "/admin/users/role",
        data={"name": "other", "role": "editor"},
    )
    assert done.status_code == 400
    assert html_escape(right.NOT_A_HOLDER) in done.text
    assert (await people.get_user("other")).roles == ("direct",)


# ------------------------------------------- notebook run hash / code race


class _RecordingProcess:
    """In-process notebook kernel stub recording every executed code string."""

    models: list[str] = []

    def __init__(
        self,
        *,
        on_start_entered: asyncio.Event | None = None,
        release_start: asyncio.Event | None = None,
    ) -> None:
        self.alive = False
        self.reads_known = True
        self.ran_codes: list[str] = []
        self._on_start_entered = on_start_entered
        self._release_start = release_start

    async def start(self) -> None:
        if self._on_start_entered is not None:
            self._on_start_entered.set()
        if self._release_start is not None:
            await self._release_start.wait()
        self.alive = True

    async def run(self, cell_id: str, code: str, timeout: float) -> Result:
        await asyncio.sleep(0)
        self.ran_codes.append(code)
        return Result("ok", [{"type": "text", "text": code}], None, None, ())

    async def send(self, message: dict[str, Any]) -> None:
        await asyncio.sleep(0)

    async def kill(self) -> None:
        await asyncio.sleep(0)
        self.alive = False


class _RecordingNotebooks(Notebooks):
    """Notebooks subclass using _RecordingProcess via the project's own seam."""

    def __init__(
        self,
        dsn: str,
        database: str | None,
        modules: list[str],
        *,
        on_start_entered: asyncio.Event | None = None,
        release_start: asyncio.Event | None = None,
        **kw: Any,
    ) -> None:
        super().__init__(dsn, database, modules, **kw)
        self._on_start_entered = on_start_entered
        self._release_start = release_start
        self.processes: list[_RecordingProcess] = []
        self.pause_after_save_code: str | None = None
        self.save_paused = asyncio.Event()
        self.release_save = asyncio.Event()

    def _new_process(self, owner: str) -> _RecordingProcess:
        proc = _RecordingProcess(
            on_start_entered=self._on_start_entered,
            release_start=self._release_start,
        )
        self.processes.append(proc)
        return proc

    async def save(self, book: Notebook) -> None:
        await super().save(book)
        if self.pause_after_save_code is not None and any(
            cell.code == self.pause_after_save_code for cell in book.cells
        ):
            self.pause_after_save_code = None
            self.save_paused.set()
            await self.release_save.wait()


async def test_notebook_run_executes_captured_code_when_cell_is_edited_during_start() -> (
    None
):
    started = asyncio.Event()
    release = asyncio.Event()
    books = _RecordingNotebooks(
        server_dsn(),
        None,
        [],
        on_start_entered=started,
        release_start=release,
    )
    book: Notebook = books.create("ana", "Race")
    cell_id = book.cells[0].id
    book.set_code(cell_id, "original = 1 + 1")

    run_task = asyncio.create_task(book.run(cell_id))
    await started.wait()
    book.set_code(cell_id, "mutated_during_start = 999")
    release.set()
    await run_task

    assert len(books.processes) == 1
    assert books.processes[0].ran_codes == ["original = 1 + 1"]


async def test_notebook_run_cell_logs_exact_executed_code_hash_under_cold_start_edit_race(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    await init_on(scratch_db, Pet)
    login_uri = dsn_with_database(scratch_db.name)
    client: AdminClient = await make_client(
        AdminConfig(
            key=KEY, notebook=NotebookMode.LOCAL, notebook_uri=login_uri
        ),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=[Pet],
    )
    await keep_edit_log_in_database(client)
    started = asyncio.Event()
    release = asyncio.Event()
    state = client.app.state.admin
    existing = state.notebooks
    assert existing is not None
    recording = _RecordingNotebooks(
        login_uri,
        scratch_db.name,
        [],
        on_start_entered=started,
        release_start=release,
        timeout=existing._timeout,
        limits=existing._limits,
        store=existing._store,
    )
    state.notebooks = recording

    csrf = {"X-CSRF-Token": csrf_token(KEY)}
    created = await client.post(
        "/notebook", headers=csrf, follow_redirects=False
    )
    assert created.status_code == 303
    book_id = created.headers["location"].rstrip("/").split("/")[-1]
    book = recording.find(None, book_id)
    assert book is not None
    cell_id = book.cells[0].id

    submitted = "executed_value = 1 + 1"
    run_task = asyncio.create_task(
        client.post(
            f"/notebook/{book_id}/cells/{cell_id}/run",
            data={"code": submitted},
            headers=csrf,
        )
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=5.0)
        raced = await client.post(
            f"/notebook/{book_id}/cells/{cell_id}/code",
            data={"code": "edited_while_starting = 999"},
            headers=csrf,
        )
    finally:
        release.set()
        ran = await run_task
    assert raced.status_code == 409
    assert "running" in raced.text.lower()
    assert "wait" in raced.text.lower() or "stop" in raced.text.lower()
    assert ran.status_code == 200

    assert len(recording.processes) == 1
    assert recording.processes[0].ran_codes == [submitted]
    run_entries = [
        entry
        async for entry in scratch_db[journal_collection(SERVICE_COLLECTION)]
        .find({"action": "notebook.run"})
        .sort([("at", -1), ("_id", -1)])
    ]
    assert run_entries
    latest = run_entries[0]
    executed = recording.processes[0].ran_codes[-1]
    assert (
        latest["detail"]["sha256"]
        == hashlib.sha256(executed.encode()).hexdigest()
    )
    assert latest["detail"]["chars"] == len(executed)


async def test_notebook_run_cell_logs_exact_executed_code_hash_under_warm_kernel_save_race(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    await init_on(scratch_db, Pet)
    login_uri = dsn_with_database(scratch_db.name)
    client: AdminClient = await make_client(
        AdminConfig(
            key=KEY, notebook=NotebookMode.LOCAL, notebook_uri=login_uri
        ),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=[Pet],
    )
    await keep_edit_log_in_database(client)
    state = client.app.state.admin
    existing = state.notebooks
    assert existing is not None
    recording = _RecordingNotebooks(
        login_uri,
        scratch_db.name,
        [],
        timeout=existing._timeout,
        limits=existing._limits,
        store=existing._store,
    )
    state.notebooks = recording

    csrf = {"X-CSRF-Token": csrf_token(KEY)}
    created = await client.post(
        "/notebook", headers=csrf, follow_redirects=False
    )
    assert created.status_code == 303
    book_id = created.headers["location"].rstrip("/").split("/")[-1]
    book = recording.find(None, book_id)
    assert book is not None
    cell_id = book.cells[0].id

    # Warm up the kernel so process.alive is already True
    warmup = await client.post(
        f"/notebook/{book_id}/cells/{cell_id}/run",
        data={"code": "warmup = 0"},
        headers=csrf,
    )
    assert warmup.status_code == 200
    assert recording.processes[0].alive is True

    # Pause run_cell right after its pre-run save() so a concurrent /code edit lands before book.run()
    submitted = "submitted_code = 42"
    recording.pause_after_save_code = submitted
    run_task = asyncio.create_task(
        client.post(
            f"/notebook/{book_id}/cells/{cell_id}/run",
            data={"code": submitted},
            headers=csrf,
        )
    )
    try:
        await asyncio.wait_for(recording.save_paused.wait(), timeout=5.0)
        raced = await client.post(
            f"/notebook/{book_id}/cells/{cell_id}/code",
            data={"code": "raced_edit = 777"},
            headers=csrf,
        )
    finally:
        recording.release_save.set()
        ran = await run_task
    assert raced.status_code in (204, 409)
    if raced.status_code == 409:
        assert "running" in raced.text.lower()
        assert "wait" in raced.text.lower() or "stop" in raced.text.lower()
    assert ran.status_code == 200

    executed = recording.processes[0].ran_codes[-1]
    assert executed == submitted
    run_entries = [
        entry
        async for entry in scratch_db[journal_collection(SERVICE_COLLECTION)]
        .find({"action": "notebook.run"})
        .sort([("at", -1), ("_id", -1)])
    ]
    assert run_entries
    latest = run_entries[0]
    assert (
        latest["detail"]["sha256"]
        == hashlib.sha256(executed.encode()).hexdigest()
    )
    assert latest["detail"]["chars"] == len(executed)
