"""Contract tests for account approvals in the admin panel (contracts/product/admin-approvals.md)."""

from __future__ import annotations

import datetime as dt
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
from beanie.exceptions import AccessError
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

pytestmark = pytest.mark.contract

PASSWORD = "a long password"
NOW = dt.datetime.now(dt.UTC)
READS = {Right.READ, Right.QUERY, Right.EDIT, Right.CREATE}


def words(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    approver = AccessRole(
        name="approver",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=READS | {Right.APPROVE_ACCOUNTS},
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
        rights=READS,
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


@pytest.fixture
async def make_server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Callable[..., Any]]]:
    async with AsyncExitStack() as stack:

        def build(**config: Any) -> Callable[..., Any]:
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

        yield build


@pytest.fixture
def server(
    make_server: Callable[..., Callable[..., Any]],
) -> Callable[..., Any]:
    return make_server()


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


# ------------------------------------------------------------ correct paths


async def test_APR_OK_01_a_holder_sees_the_people_who_wait(
    server: Callable[..., Any], approvals: Approvals
) -> None:
    await wait_for(approvals, "g-1", "new@corp.example")
    await wait_for(approvals, "g-2", "other@corp.example", provider="github")
    ann = await logged_in(server, "ann")
    response = await ann.get("/admin/approvals")
    assert response.status_code == 200
    page = words(response.text)
    assert "new@corp.example" in page
    assert "other@corp.example" in page
    assert "google" in page
    assert "github" in page


async def test_APR_OK_02_approve_lets_the_person_in_with_a_role(
    server: Callable[..., Any],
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
    assert response.headers["location"].endswith("flash=approved")
    assert await approvals.state("google", "g-1", now=NOW) == ACTIVE
    [entry] = await entries(scratch_db, "approve_account")
    assert entry["detail"]["email"] == "new@corp.example"
    assert entry["detail"]["provider"] == "google"
    assert entry["detail"]["role"] == "orders-reader"
    assert entry["user"] == await person_id(ann, "ann")


async def test_APR_OK_03_reject_keeps_a_record_and_blocks_a_new_request(
    server: Callable[..., Any],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    response = await ann.post("/admin/approvals/reject", data={"id": found.id})
    assert response.status_code == 303
    assert response.headers["location"].endswith("flash=rejected")
    assert await approvals.state("google", "g-1", now=NOW) == REJECTED
    assert len(await entries(scratch_db, "reject_account")) == 1
    with pytest.raises(AccessError) as caught:
        await wait_for(approvals)
    assert "this request was rejected" in str(caught.value)
    assert "Ask a person who approves accounts to bring it back" in str(
        caught.value
    )


async def test_APR_OK_04_restore_brings_a_rejected_request_back(
    server: Callable[..., Any],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    await ann.post("/admin/approvals/reject", data={"id": found.id})
    response = await ann.post(
        "/admin/approvals/restore", data={"id": found.id}
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("flash=restored")
    assert await approvals.state("google", "g-1", now=NOW) == WAITING
    [entry] = await entries(scratch_db, "restore_account")
    assert entry["user"] == await person_id(ann, "ann")


async def test_APR_OK_05_the_same_person_again_is_the_same_request(
    approvals: Approvals,
) -> None:
    first = await wait_for(approvals)
    again = await wait_for(approvals)
    assert again.id == first.id


async def test_APR_OK_06_another_approver_decides_my_request(
    server: Callable[..., Any], approvals: Approvals
) -> None:
    found = await wait_for(approvals, "g-9", "ann")
    sam = await logged_in(server, "sam")
    response = await sam.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    assert response.status_code == 303


async def test_APR_OK_07_the_role_of_the_default_setting_is_chosen_first(
    make_server: Callable[..., Callable[..., Any]], approvals: Approvals
) -> None:
    server = make_server(approval_default_role="orders-reader")
    await wait_for(approvals)
    ann = await logged_in(server, "ann")
    html = (await ann.get("/admin/approvals")).text
    option = re.search(r'<option value="orders-reader"[^>]*>', html)
    assert option is not None
    assert "selected" in option.group(0)


async def test_APR_OK_08_the_list_holds_only_roles_the_approver_could_give(
    server: Callable[..., Any], approvals: Approvals
) -> None:
    await wait_for(approvals)
    sam = await logged_in(server, "sam")
    html = (await sam.get("/admin/approvals")).text
    assert 'value="orders-reader"' in html
    assert 'value="approver"' not in html


async def test_APR_OK_09_a_request_that_ran_out_is_removed_and_logged(
    make_server: Callable[..., Callable[..., Any]],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    server = make_server(approval_days=7)
    old = NOW - dt.timedelta(days=8)
    made = Approvals(scratch_db, approval_days=7)
    await made.request("google", "g-old", "old@corp.example", now=old)
    ann = await logged_in(server, "ann")
    page = words((await ann.get("/admin/approvals")).text)
    assert "old@corp.example" not in page
    [entry] = await entries(scratch_db, "expire_account")
    assert entry["user"] == "system"


async def test_APR_OK_10_after_expiry_the_person_may_ask_again(
    accounts: Accounts, scratch_db: AsyncDatabase[Any]
) -> None:
    approvals = Approvals(scratch_db, approval_days=7)
    old = NOW - dt.timedelta(days=8)
    await approvals.request("google", "g-old", "old@corp.example", now=old)
    again = await approvals.request(
        "google", "g-old", "old@corp.example", now=NOW
    )
    assert again.status == WAITING


# ----------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    "call",
    [
        ("get", "/admin/approvals", None),
        ("post", "/admin/approvals/approve", {"id": "x", "role": "viewer"}),
        ("post", "/admin/approvals/reject", {"id": "x"}),
        ("post", "/admin/approvals/restore", {"id": "x"}),
    ],
)
async def test_APR_NO_01_without_the_right_every_page_is_403(
    server: Callable[..., Any],
    approvals: Approvals,
    call: tuple[str, str, dict[str, str] | None],
) -> None:
    await wait_for(approvals)
    method, path, data = call
    for name in ("ed", "root"):
        client = await logged_in(server, name)
        response = await (
            client.get(path)
            if method == "get"
            else client.post(path, data=data)
        )
        assert response.status_code == 403, name
        page = words(response.text)
        assert "You need the right Approve accounts." in page
        assert "This is for people who approve accounts" in page
    assert await approvals.state("google", "g-1", now=NOW) == WAITING


async def test_APR_NO_02_nobody_is_waiting_under_that_id(
    server: Callable[..., Any],
) -> None:
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/admin/approvals/approve",
        data={"id": "64b000000000000000000000", "role": "orders-reader"},
    )
    assert response.status_code == 400
    page = words(response.text)
    assert "no one is waiting under that id" in page
    assert "The list may have changed; reload it." in page


async def test_APR_NO_03_an_unknown_role_is_refused(
    server: Callable[..., Any], approvals: Approvals
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/admin/approvals/approve", data={"id": found.id, "role": "nosuch"}
    )
    assert response.status_code == 400
    page = words(response.text)
    assert "there is no role 'nosuch'" in page
    assert "Roles:" in page
    assert "admin" in page
    assert await approvals.state("google", "g-1", now=NOW) == WAITING


async def test_APR_NO_04_a_role_above_the_approver_is_refused(
    server: Callable[..., Any],
    approvals: Approvals,
    scratch_db: AsyncDatabase[Any],
) -> None:
    found = await wait_for(approvals)
    sam = await logged_in(server, "sam")
    response = await sam.post(
        "/admin/approvals/approve", data={"id": found.id, "role": "approver"}
    )
    assert response.status_code == 400
    assert "you cannot give it" in words(response.text)
    assert await approvals.state("google", "g-1", now=NOW) == WAITING
    assert await entries(scratch_db, "approve_account") == []


async def test_APR_NO_05_nobody_decides_their_own_request(
    server: Callable[..., Any],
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
    page = words(response.text)
    assert "you cannot decide your own request" in page
    assert "Another person who approves accounts must do it." in page
    assert await approvals.state("google", "g-9", now=NOW) == WAITING
    assert await entries(scratch_db, "approve_account") == []


async def test_APR_NO_06_only_a_rejected_request_is_restored(
    server: Callable[..., Any], approvals: Approvals
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/admin/approvals/restore", data={"id": found.id}
    )
    assert response.status_code == 400
    page = words(response.text)
    assert "that request is not rejected" in page
    assert "Only a rejected request can be brought back." in page


async def test_APR_NO_07_a_decided_request_is_not_decided_twice(
    server: Callable[..., Any], approvals: Approvals
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    data = {"id": found.id, "role": "orders-reader"}
    assert (
        await ann.post("/admin/approvals/approve", data=data)
    ).status_code == 303
    again = await ann.post("/admin/approvals/approve", data=data)
    assert again.status_code == 400
    assert "no one is waiting under that id" in words(again.text)


async def test_APR_NO_08_a_full_list_refuses_a_new_request(
    accounts: Accounts, scratch_db: AsyncDatabase[Any]
) -> None:
    approvals = Approvals(scratch_db, max_waiting=1)
    await approvals.request("google", "g-1", "a@corp.example", now=NOW)
    with pytest.raises(AccessError) as caught:
        await approvals.request("google", "g-2", "b@corp.example", now=NOW)
    assert "too many people wait for approval, try later" in str(caught.value)
    assert "A person who approves accounts has to decide first." in str(
        caught.value
    )
    same = await approvals.request("google", "g-1", "a@corp.example", now=NOW)
    assert same.status == WAITING
    other = await approvals.request("github", "h-1", "c@corp.example", now=NOW)
    assert other.status == WAITING


async def test_APR_NO_09_a_restore_into_a_full_list_is_refused(
    accounts: Accounts, scratch_db: AsyncDatabase[Any]
) -> None:
    approvals = Approvals(scratch_db, max_waiting=1)
    first = await approvals.request("google", "g-1", "a@corp.example", now=NOW)
    await approvals.reject(first.id, Approver(uid="u1"), now=NOW)
    await approvals.request("google", "g-2", "b@corp.example", now=NOW)
    with pytest.raises(AccessError) as caught:
        await approvals.restore(first.id, Approver(uid="u1"), now=NOW)
    assert "too many people wait for approval, try later" in str(caught.value)


async def test_APR_NO_10_without_a_log_nothing_is_decided(
    make_server: Callable[..., Callable[..., Any]], approvals: Approvals
) -> None:
    server = make_server(history=False)
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    response = await ann.post(
        "/admin/approvals/approve",
        data={"id": found.id, "role": "orders-reader"},
    )
    assert response.status_code == 400
    assert (
        "the edit log is not available, so nothing was decided: a decision "
        "about who may come in is always written down" in words(response.text)
    )
    assert await approvals.state("google", "g-1", now=NOW) == WAITING


async def test_APR_NO_11_a_post_without_the_csrf_token_is_refused(
    server: Callable[..., Any], approvals: Approvals
) -> None:
    found = await wait_for(approvals)
    ann = await logged_in(server, "ann")
    ann.headers.pop("x-csrf-token")
    response = await ann.post("/admin/approvals/reject", data={"id": found.id})
    assert response.status_code == 403
    assert await approvals.state("google", "g-1", now=NOW) == WAITING


async def test_APR_NO_12_the_page_does_not_exist_outside_the_server_mode(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    assert (await local.get("/admin/approvals")).status_code == 404


async def test_APR_NO_13_the_text_of_an_email_does_not_run(
    server: Callable[..., Any], approvals: Approvals
) -> None:
    await wait_for(approvals, "g-x", "<script>alert(1)</script>@x.example")
    ann = await logged_in(server, "ann")
    html = (await ann.get("/admin/approvals")).text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
