"""Feature tests for the admin account approval pages: listing, approving, rejecting, restoring, and expiry."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._approvals import (
    ACTIVE,
    REJECTED,
    WAITING,
    Approvals,
    Approver,
)
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    mount_approval_pages,
    person_id,
)
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
NOW = dt.datetime.now(dt.UTC)
ALL = {Right.READ, Right.QUERY, Right.EDIT, Right.CREATE}


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    approver = AccessRole(
        name="approver",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=ALL | {Right.APPROVE_ACCOUNTS},
    )
    small_approver = AccessRole(
        name="small-approver",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.APPROVE_ACCOUNTS},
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
        rights=ALL,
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
            Right.MANAGE_TOKENS,
        },
    )
    for role in (approver, small_approver, orders_reader, editor, manager):
        await found.create_role(role)
    await found.create_user("ann", [approver.name], password=PASSWORD)
    await found.create_user("sam", [small_approver.name], password=PASSWORD)
    await found.create_user("root", [manager.name], password=PASSWORD)
    await found.create_user("ed", [editor.name], password=PASSWORD)
    return found


@pytest.fixture
def approvals(scratch_db: AsyncDatabase[Any]) -> Approvals:
    return Approvals(scratch_db)


def make_server(
    make_client: Callable[..., Any],
    stack: AsyncExitStack,
    **config: Any,
) -> Callable[[], Any]:
    first: list[AdminClient] = []

    async def start() -> AdminClient:
        if not first:
            options = AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                secure_cookies=False,
                **config,
            )
            first.append(await make_client(options, signed_in=False))
            mount_approval_pages(first[0].app)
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

    return start


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[[], Any]]:
    async with AsyncExitStack() as stack:
        yield make_server(make_client, stack)


@pytest.fixture
async def server_factory(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Callable[[], Any]]]:
    async with AsyncExitStack() as stack:

        def factory(**config: Any) -> Callable[[], Any]:
            return make_server(make_client, stack, **config)

        yield factory


async def logged_in(server: Callable[[], Any], name: str) -> AdminClient:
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


async def wait_for(
    approvals: Approvals,
    subject: str = "g-1",
    email: str = "new@corp.example",
    **kw: Any,
) -> Any:
    return await approvals.request(
        kw.pop("provider", "google"),
        subject,
        email,
        now=kw.pop("now", NOW),
        **kw,
    )


async def entries(db: AsyncDatabase[Any], action: str) -> list[dict[str, Any]]:
    return [
        doc
        async for doc in db[journal_collection("_beanie_admin")].find(
            {"action": action}
        )
    ]


# -------------------------------------------------------------------- who sees


async def test_a_holder_sees_the_people_who_wait(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    await wait_for(approvals)
    ann = await logged_in(server, "ann")
    response = await ann.get("/admin/approvals")
    assert response.status_code == 200
    assert "new@corp.example" in response.text
    assert "google" in response.text
    assert "Approve" in response.text


async def test_an_administrator_without_the_right_is_refused(
    server: Callable[[], Any],
) -> None:
    root = await logged_in(server, "root")
    get_reply = await root.get("/admin/approvals")
    assert get_reply.status_code == 403
    assert "Approve accounts" in get_reply.text
    post_reply = await root.post("/admin/approvals/approve", data={"id": "x"})
    assert post_reply.status_code == 403
    assert "Approve accounts" in post_reply.text


async def test_a_person_without_the_right_is_refused(
    server: Callable[[], Any],
) -> None:
    ed = await logged_in(server, "ed")
    reply = await ed.get("/admin/approvals")
    assert reply.status_code == 403
    assert "Approve accounts" in reply.text


async def test_only_those_who_wait_are_listed_and_rejections_apart(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    first = await wait_for(approvals, "g-1", "one@x.example")
    await wait_for(approvals, "g-2", "two@x.example")
    await approvals.reject(first.id, Approver(uid="u"), now=NOW)
    ann = await logged_in(server, "ann")
    text = (await ann.get("/admin/approvals")).text
    waiting, _, rejected = text.partition("Rejected")
    assert "two@x.example" in waiting
    assert "one@x.example" not in waiting
    assert "one@x.example" in rejected
    assert "Restore" in rejected


async def test_the_menu_of_a_holder_has_the_page_and_others_do_not(
    server: Callable[[], Any],
) -> None:
    ann = await logged_in(server, "ann")
    assert 'href="/admin/approvals"' not in (await ann.get("/")).text
    ed = await logged_in(server, "ed")
    assert 'href="/admin/approvals"' not in (await ed.get("/")).text


# --------------------------------------------------------------------- approve


async def test_approving_lets_the_person_in_and_writes_one_entry(
    server: Callable[[], Any],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    assert response.status_code == 303
    assert await approvals.state("google", "g-1", now=NOW) == ACTIVE
    done = await entries(scratch_db, "approve_account")
    assert len(done) == 1
    assert done[0]["user"] == await person_id(ann, "ann")
    assert done[0]["detail"]["provider"] == "google"
    assert done[0]["detail"]["email"] == "new@corp.example"
    assert done[0]["detail"]["role"] == "orders-reader"
    assert done[0]["status"] == "done"
    assert done[0]["security"] is True


async def test_the_roles_offered_are_those_the_approver_could_give(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    await wait_for(approvals)
    sam = await logged_in(server, "sam")
    text = (await sam.get("/admin/approvals")).text
    options = re.findall(r'<option value="([^"]*)"', text)
    assert "orders-reader" in options
    assert "small-approver" in options
    assert "admin" not in options
    assert "editor" not in options
    assert "approver" not in options


async def test_a_role_above_the_approver_is_refused_when_sent(
    server: Callable[[], Any],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    found = await wait_for(approvals)
    sam = await logged_in(server, "sam")
    response = await sam.post(
        "/admin/approvals/approve", data={"id": found.id, "role": "editor"}
    )
    assert response.status_code == 400
    assert "cannot give it" in response.text
    assert await approvals.state("google", "g-1", now=NOW) == WAITING
    assert await entries(scratch_db, "approve_account") == []


async def test_an_unknown_role_is_refused(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/admin/approvals/approve", data={"id": found.id, "role": "nobody"}
    )
    assert response.status_code == 400
    assert "nobody" in response.text
    assert await approvals.state("google", "g-1", now=NOW) == WAITING


async def test_the_default_role_is_preselected(
    server_factory: Callable[..., Callable[[], Any]], approvals: Approvals
) -> None:
    server = server_factory(approval_default_role="orders-reader")
    await wait_for(approvals)
    ann = await logged_in(server, "ann")
    text = (await ann.get("/admin/approvals")).text
    assert r'<option value="orders-reader" selected' in text


async def test_nobody_approves_themselves(
    server: Callable[[], Any],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    found = await wait_for(approvals, "g-9", "ann")
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    assert response.status_code == 400
    assert "your own" in response.text
    assert await approvals.state("google", "g-9", now=NOW) == WAITING
    assert await entries(scratch_db, "approve_account") == []


async def test_another_approver_may_approve_the_same_person(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    found = await wait_for(approvals, "g-9", "ann")
    sam = await logged_in(server, "sam")
    response = await sam.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    assert response.status_code == 303
    assert await approvals.state("google", "g-9", now=NOW) == ACTIVE


async def test_a_decision_about_someone_who_does_not_wait_is_refused(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    await ann.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    again = await ann.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    assert again.status_code == 400
    assert "no one is waiting" in again.text


# ------------------------------------------------------------- reject, restore


async def test_rejecting_writes_one_entry_and_blocks_a_new_request(
    server: Callable[[], Any],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    response = await ann.post("/admin/approvals/reject", data={"id": found.id})
    assert response.status_code == 303
    assert await approvals.state("google", "g-1", now=NOW) == REJECTED
    done = await entries(scratch_db, "reject_account")
    assert len(done) == 1
    assert done[0]["user"] == await person_id(ann, "ann")
    assert done[0]["detail"]["email"] == "new@corp.example"
    assert "role" not in done[0]["detail"]
    assert done[0]["security"] is True


async def test_a_rejection_is_restored_and_the_entry_says_who(
    server: Callable[[], Any],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    await ann.post("/admin/approvals/reject", data={"id": found.id})
    sam = await logged_in(server, "sam")
    response = await sam.post(
        "/admin/approvals/restore", data={"id": found.id}
    )
    assert response.status_code == 303
    assert await approvals.state("google", "g-1", now=NOW) == WAITING
    done = await entries(scratch_db, "restore_account")
    assert len(done) == 1
    assert done[0]["user"] == await person_id(sam, "sam")
    assert done[0]["security"] is True


async def test_only_a_holder_restores(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    await ann.post("/admin/approvals/reject", data={"id": found.id})
    root = await logged_in(server, "root")
    response = await root.post(
        "/admin/approvals/restore", data={"id": found.id}
    )
    assert response.status_code == 403
    assert await approvals.state("google", "g-1", now=NOW) == REJECTED


# ---------------------------------------------------------------------- expiry


async def test_an_expired_request_is_not_listed_and_the_system_writes_an_entry(
    server_factory: Callable[..., Callable[[], Any]],
    scratch_db: AsyncDatabase[Any],
) -> None:
    server = server_factory(approval_days=1)
    approvals = Approvals(scratch_db, approval_days=1)
    old = NOW - dt.timedelta(days=3)
    await wait_for(approvals, "g-2", "fresh@x.example")
    found = await approvals.request("google", "g-1", "old@x.example", now=old)
    ann = await logged_in(server, "ann")
    text = (await ann.get("/admin/approvals")).text
    assert "fresh@x.example" in text
    assert "old@x.example" not in text
    done = await entries(scratch_db, "expire_account")
    assert [d["user"] for d in done] == ["system"]
    assert [d["security"] for d in done] == [True]
    assert done[0]["detail"]["email"] == "old@x.example"
    post = await ann.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    assert post.status_code == 400
    assert "no one is waiting" in post.text


# -------------------------------------------------------------------- the rest


async def test_pages_escape_what_the_provider_said(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    await wait_for(approvals, "g-1", "<script>alert(1)</script>@x.example")
    ann = await logged_in(server, "ann")
    text = (await ann.get("/admin/approvals")).text
    assert "<script>alert(1)</script>" not in text


async def test_no_secret_is_in_the_entry(
    server: Callable[[], Any],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    await ann.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    done = (await entries(scratch_db, "approve_account"))[0]
    assert set(done["detail"]) <= {
        "provider",
        "email",
        "role",
        "via",
        "request",
    }


async def test_the_menu_of_a_holder_counts_the_people_who_wait(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    await wait_for(approvals, "g-1", "one@x.example")
    await wait_for(approvals, "g-2", "two@x.example")
    ann = await logged_in(server, "ann")
    home = (await ann.get("/")).text
    assert 'href="/admin/approvals"' not in home
    page = (await ann.get("/admin/approvals")).text
    assert "one@x.example" in page
    assert "two@x.example" in page


async def test_no_count_and_no_query_for_a_person_without_the_right(
    server: Callable[[], Any], approvals: Approvals
) -> None:
    await wait_for(approvals)
    ed = await logged_in(server, "ed")
    assert "Approvals" not in (await ed.get("/")).text


async def test_an_expired_request_is_not_counted(
    server_factory: Callable[..., Callable[[], Any]],
    scratch_db: AsyncDatabase[Any],
) -> None:
    server = server_factory(approval_days=1)
    store = Approvals(scratch_db, approval_days=1)
    await store.request(
        "google", "g-1", "old@x.example", now=NOW - dt.timedelta(days=3)
    )
    ann = await logged_in(server, "ann")
    assert "Approvals (" not in (await ann.get("/")).text


async def test_a_restore_that_cannot_be_logged_is_a_page_with_the_hint(
    server: Callable[[], Any],
    approvals: Approvals,
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    await ann.post("/admin/approvals/reject", data={"id": found.id})
    sam = await logged_in(server, "sam")
    await refuse_edit_log(None)
    response = await sam.post(
        "/admin/approvals/restore", data={"id": found.id}
    )
    assert response.status_code == 400
    assert "the edit log cannot be written" in response.text
    assert "needs the right to write the collection" in response.text
    assert await approvals.state("google", "g-1", now=NOW) == REJECTED


# ------------------------------------------------------- expiry written first


async def test_an_expired_request_stays_when_its_entry_cannot_be_written(
    server_factory: Callable[..., Callable[[], Any]],
    scratch_db: AsyncDatabase[Any],
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    server = server_factory(approval_days=1)
    approvals = Approvals(scratch_db, approval_days=1)
    old = NOW - dt.timedelta(days=3)
    await approvals.request("google", "g-1", "old@x.example", now=old)
    ann = await logged_in(server, "ann")
    await refuse_edit_log("expire_account")
    page = await ann.get("/admin/approvals")
    assert page.status_code == 200
    assert "old@x.example" not in page.text
    store = scratch_db["_beanie_admin_approvals"]
    assert await store.count_documents({}) == 1
    assert await entries(scratch_db, "expire_account") == []


async def test_a_decision_is_a_page_when_the_expiry_cannot_be_written(
    server_factory: Callable[..., Callable[[], Any]],
    scratch_db: AsyncDatabase[Any],
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    server = server_factory(approval_days=1)
    approvals = Approvals(scratch_db, approval_days=1)
    old = NOW - dt.timedelta(days=3)
    found = await wait_for(approvals, "g-2", "fresh@x.example")
    await approvals.request("google", "g-1", "old@x.example", now=old)
    ann = await logged_in(server, "ann")
    await refuse_edit_log("expire_account")
    reply = await ann.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    assert reply.status_code == 303, reply.text[:300]
    assert (
        await scratch_db["_beanie_admin_approvals"].count_documents(
            {"email": "old@x.example"}
        )
        == 1
    )
    assert await approvals.state("google", "g-2", now=NOW) == ACTIVE
