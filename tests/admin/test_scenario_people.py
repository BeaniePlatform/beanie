"""People on a server panel: what one person cannot reach of another, who decides who comes in, and races."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from html import unescape
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import (
    AccessError,
    ExpectedCountError,
    RevisionChangedError,
)
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._approvals import (
    ACTIVE,
    REJECTED,
    WAITING,
    Approvals,
)
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import ActionContext, AdminConfig, ModelAdmin
from beanie.platform.admin._edit_pages import EditPages
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    mount_approval_pages,
    open_admin_client,
    refuse_edit_log_writes,
    session_cookie_of,
)
from tests.support.admin_flow import (
    another_browser,
    edit_inline,
    editable_fields,
    inline_edit,
    notice_of,
    sign_in,
    token_of,
)
from tests.support.chat_provider import ProviderScript, call, say
from tests.support.database import init_on

pytestmark = pytest.mark.scenario

PASSWORD = "a long password"
SERVER = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=False,
    assistant=True,
)
NOW = dt.datetime.now(dt.UTC)
COUNT = {"collection": "pe_orders", "pipeline": [{"$count": "n"}]}
CHAT_ID = re.compile(r"panel\?chat=([0-9a-f]{24})")
SESSION_KEY = "sk-openai-api-0123456789abcdef"


class Order(Document):
    item: str

    class Settings:
        name = "pe_orders"
        use_revision = True


def words(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


@pytest.fixture(autouse=True)
def environment(monkeypatch: Any) -> None:
    for name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    approver = AccessRole(
        name="approver",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=frozenset(
            {Right.READ, Right.QUERY, Right.ASSISTANT, Right.APPROVE_ACCOUNTS}
        ),
    )
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY, Right.ASSISTANT}),
    )
    for role in (approver, viewer):
        await found.create_role(role)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("ann", [approver.name], password=PASSWORD)
    await found.create_user("bob", [viewer.name], password=PASSWORD)
    return found


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Order], ...]:
    await init_on(scratch_db, Order, skip_indexes=True)
    await Order.insert_many([Order(item="lamp"), Order(item="desk")])
    return (Order,)


@pytest.fixture
async def visit(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    """A person at a time: each call is a fresh browser on the same panel."""
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def person(
            name: str, config: AdminConfig = SERVER
        ) -> AdminClient:
            if not first:
                first.append(await make_client(config, signed_in=False))
                mount_approval_pages(first[0].app)
                client = first[0]
            else:
                client = await stack.enter_async_context(
                    another_browser(first[0])
                )
            await sign_in(client, name, PASSWORD, SERVER_SECRET)
            return client

        yield person


async def test_adm_61_a_person_reaches_nothing_of_another_and_approvals_follow_the_rules(
    visit: Callable[..., Any],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    script(say("Two orders."))
    ann = await visit("ann")
    bob = await visit("bob")

    # ann has a saved query, a chat and a key for this session
    saved = await ann.post(
        "/c/pe_orders/query/save",
        data={"q": json.dumps(COUNT), "name": "count_all"},
    )
    assert saved.status_code == 303
    asked = await ann.post("/assistant/ask", data={"text": "private words"})
    (chat_id,) = set(CHAT_ID.findall(asked.text))
    await ann.post(
        "/keys/add", data={"provider": "openai", "key": SESSION_KEY}
    )
    assert "...cdef" in (await ann.get("/keys")).text

    # bob sees none of it: not the query, the chat or the key
    assert "count_all" not in (await bob.get("/c/pe_orders/query")).text
    used = await bob.get("/c/pe_orders/query?use=count_all")
    assert '"$count": "n"' not in unescape(used.text)
    removed = await bob.post(
        "/c/pe_orders/query/delete", data={"name": "count_all"}
    )
    assert removed.status_code == 400
    assert "no saved query" in removed.text
    overwritten = await bob.post(
        "/c/pe_orders/query/save",
        data={
            "q": json.dumps({"collection": "pe_orders", "pipeline": []}),
            "name": "count_all",
        },
    )
    assert overwritten.status_code == 303
    mine = await ann.get("/c/pe_orders/query?use=count_all")
    assert '"$count"' in unescape(mine.text)
    rows = await scratch_db["_beanie_admin_saved_queries"].find({}).to_list()
    assert sorted(row["owner_name"] for row in rows) == ["ann", "bob"]
    seen = await bob.get(f"/assistant/panel?chat={chat_id}")
    assert "private words" not in seen.text
    assert chat_id not in CHAT_ID.findall(
        (await bob.get("/assistant/panel")).text
    )
    await bob.post("/assistant/drop", data={"chat": chat_id})
    await bob.post("/assistant/clear")
    assert "private words" in (await ann.get("/assistant/panel")).text
    assert "...cdef" not in (await bob.get("/keys")).text
    await bob.post("/keys/delete", data={"provider": "openai"})
    assert "...cdef" in (await ann.get("/keys")).text

    # people wait to be let in
    approvals = Approvals(scratch_db)
    waiting = await approvals.request(
        "google", "g-1", "new@corp.example", now=NOW
    )
    doomed = await approvals.request(
        "google", "g-2", "late@corp.example", now=NOW
    )
    mine_own = await approvals.request("google", "g-3", "ann", now=NOW)

    approved = await ann.post(
        "/admin/approvals/approve", data={"id": waiting.id, "role": "viewer"}
    )
    assert approved.status_code == 303
    assert await approvals.state("google", "g-1", now=NOW) == ACTIVE

    rejected = await ann.post(
        "/admin/approvals/reject", data={"id": doomed.id}
    )
    assert rejected.status_code == 303
    assert await approvals.state("google", "g-2", now=NOW) == REJECTED
    with pytest.raises(AccessError) as blocked:
        await approvals.request("google", "g-2", "late@corp.example", now=NOW)
    assert "this request was rejected" in str(blocked.value)
    later = NOW + dt.timedelta(days=approvals.rejected_days + 1)
    again = await approvals.request(
        "google", "g-2", "late@corp.example", now=later
    )
    assert again.status == WAITING
    restored_target = await approvals.request(
        "google", "g-4", "back@corp.example", now=NOW
    )
    await ann.post("/admin/approvals/reject", data={"id": restored_target.id})
    restored = await ann.post(
        "/admin/approvals/restore", data={"id": restored_target.id}
    )
    assert restored.status_code == 303
    assert await approvals.state("google", "g-4", now=NOW) == WAITING

    own = await ann.post(
        "/admin/approvals/approve", data={"id": mine_own.id, "role": "viewer"}
    )
    assert own.status_code == 400
    assert "you cannot decide your own request" in words(own.text)
    assert await approvals.state("google", "g-3", now=NOW) == WAITING

    # the log of these decisions is for the administrator alone
    root = await visit("root")
    journal = await root.get("/admin/security")
    assert journal.status_code == 200
    listed = re.findall(
        r'<span class="mono">(\w+_account)(?: <span[^>]*>failed</span>)?</span>',
        journal.text,
    )
    assert sorted(listed) == [
        "approve_account",
        "reject_account",
        "reject_account",
        "restore_account",
    ]
    stored = [
        row["action"]
        async for row in scratch_db[journal_collection("_beanie_admin")].find(
            {
                "action": {
                    "$in": [
                        "approve_account",
                        "reject_account",
                        "restore_account",
                    ]
                }
            }
        )
    ]
    assert sorted(stored) == sorted(listed)
    assert (await ann.get("/admin/security")).status_code == 403
    assert (await bob.get("/admin/security")).status_code == 403


HISTORY_HINT = (
    "Turn the history on: AdminConfig(history=True), or history = true "
    "at the top of the config file."
)


def close_orders(context: ActionContext) -> str:
    """Close the selected orders."""
    CLOSED.append(len(context.ids))
    return f"Closed {len(context.ids)} orders."


CLOSED: list[int] = []


class OrderAdmin(ModelAdmin):
    actions = [close_orders]


async def test_adm_71_without_a_log_nothing_about_people_or_decisions_is_changed(
    visit: Callable[..., Any],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    off = SERVER.model_copy(update={"history": False})
    root = await visit("root", off)
    await accounts.create_token("bob", "laptop")
    plain = {"mode": "read-only", "collections": "all", "all": ["READ"]}
    for path, data in (
        ("/admin/users/add", {"name": "newbie", "role": "viewer"}),
        ("/admin/roles/add", {"name": "keepers", **plain}),
        ("/admin/tokens/revoke", {"user": "bob", "name": "laptop"}),
    ):
        answer = await root.post(path, data=data)
        assert answer.status_code == 400, path
        assert HISTORY_HINT in unescape(answer.text), path
    assert "newbie" not in [user.name for user in await accounts.users()]
    assert "keepers" not in {role.name for role in await accounts.roles()}
    assert [token.name for token in await accounts.tokens("bob")] == ["laptop"]

    # a decision about who may come in is not made without the log either
    approvals = Approvals(scratch_db)
    waiting = await approvals.request(
        "google", "g-1", "new@corp.example", now=NOW
    )
    ann = await visit("ann", off)
    decided = await ann.post(
        "/admin/approvals/approve", data={"id": waiting.id, "role": "viewer"}
    )
    assert decided.status_code == 400
    assert (
        "the edit log is not available, so nothing was decided: a decision "
        "about who may come in is always written down" in words(decided.text)
    )
    assert await approvals.state("google", "g-1", now=NOW) == WAITING
    assert [
        entry
        async for entry in scratch_db[
            journal_collection("_beanie_admin")
        ].find(
            {
                "status": "done",
                "action": {"$regex": "^(user|role|token|approve)"},
            }
        )
    ] == []


async def test_adm_71_a_log_that_cannot_be_written_stops_an_action_and_a_decision(
    make_client: Callable[..., Any],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await make_client(
        SERVER, signed_in=False, models=[Order], registry={Order: OrderAdmin}
    )
    await sign_in(client, "root", PASSWORD, SERVER_SECRET)
    chosen = [
        str(doc["_id"]) async for doc in scratch_db["pe_orders"].find({})
    ]
    CLOSED.clear()
    ran = await client.post(
        "/c/pe_orders/action/run",
        data={"action": "close_orders", "id": chosen},
    )
    assert ran.status_code == 200
    assert "Closed 2 orders." in ran.text
    entry = await scratch_db[journal_collection("_beanie_admin")].find_one(
        {"security": False, "collection": "pe_orders"}
    )
    assert entry is not None
    assert CLOSED == [2]

    # from now on the log refuses entries of actions and decisions
    await refuse_edit_log_writes(scratch_db, entry["action"])
    refused = await client.post(
        "/c/pe_orders/action/run",
        data={"action": "close_orders", "id": chosen},
    )
    assert refused.status_code == 503
    assert "edit log cannot be written" in unescape(refused.text)
    assert CLOSED == [2]
    assert (
        await scratch_db[journal_collection("_beanie_admin")].count_documents(
            {"security": False, "collection": "pe_orders"}
        )
        == 1
    )
    approvals = Approvals(scratch_db)
    waiting = await approvals.request(
        "google", "g-9", "new@corp.example", now=NOW
    )
    await refuse_edit_log_writes(scratch_db, "approve_account")
    mount_approval_pages(client.app)
    decided = await client.post(
        "/admin/approvals/approve", data={"id": waiting.id, "role": "viewer"}
    )
    assert decided.status_code == 400
    assert notice_of(decided.text).startswith(
        "the edit log cannot be written, so nothing was changed"
    )
    assert await approvals.state("google", "g-9", now=NOW) == WAITING
    assert (
        await scratch_db[journal_collection("_beanie_admin")].count_documents(
            {"action": "approve_account"}
        )
        == 0
    )


ROUNDS = 15


async def test_adm_88_two_inline_saves_of_one_field_at_once_leave_exactly_one_winner(
    visit: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    root = await visit("root")
    other = await visit("root")
    for round_ in range(ROUNDS):
        made = await Order(item=f"inline-{round_}").insert()
        old = f"inline-{round_}"
        first, second = await asyncio.gather(
            inline_edit(root, "pe_orders", made.id, "item", old, "by-first"),
            inline_edit(other, "pe_orders", made.id, "item", old, "by-second"),
        )
        assert sorted([first["status"], second["status"]]) == [
            "conflict",
            "saved",
        ], round_
        stored = await scratch_db["pe_orders"].find_one({"_id": made.id})
        assert stored is not None
        kept = stored["item"]
        assert kept == (
            "by-first" if first["status"] == "saved" else "by-second"
        )


async def test_adm_88_two_administrators_removing_each_other_never_leave_none(
    visit: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.create_user("boss", [ADMINISTRATOR.name], password=PASSWORD)
    root = await visit("root")
    boss = await visit("boss")
    answers = await asyncio.gather(
        root.post("/admin/users/delete", data={"name": "boss"}),
        boss.post("/admin/users/delete", data={"name": "root"}),
    )
    codes = sorted(answer.status_code for answer in answers)
    assert codes.count(303) <= 1, codes
    assert await accounts.admin_count() >= 1
    left = {user.name for user in await accounts.users()} & {"root", "boss"}
    assert len(left) >= 1


async def test_adm_88_two_administrators_demoting_each_other_never_leave_none(
    visit: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.create_user("boss", [ADMINISTRATOR.name], password=PASSWORD)
    root = await visit("root")
    boss = await visit("boss")
    answers = await asyncio.gather(
        root.post(
            "/admin/users/role", data={"name": "boss", "role": "viewer"}
        ),
        boss.post(
            "/admin/users/role", data={"name": "root", "role": "viewer"}
        ),
    )
    codes = sorted(answer.status_code for answer in answers)
    assert codes.count(303) <= 1, codes
    assert await accounts.admin_count() >= 1


async def test_adm_88_two_requests_to_be_let_in_make_one_waiting_request(
    scratch_db: AsyncDatabase[Any], accounts: Accounts
) -> None:
    for round_ in range(ROUNDS):
        first, second = Approvals(scratch_db), Approvals(scratch_db)
        email = f"new{round_}@corp.example"
        asked = await asyncio.gather(
            first.request("google", f"g-{round_}", email, now=NOW),
            second.request("google", f"g-{round_}", email, now=NOW),
        )
        assert asked[0].id == asked[1].id
        waiting = [
            row
            async for row in scratch_db["_beanie_admin_approvals"].find(
                {"provider": "google", "subject": f"g-{round_}"}
            )
        ]
        assert len(waiting) == 1, round_


async def test_adm_89_a_restart_keeps_the_session_the_query_the_chat_the_key_and_the_log(
    admin_models: tuple[type[Order], ...],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    script(say("Two orders."))
    async with open_admin_client(
        scratch_db, SERVER, signed_in=False, models=[Order]
    ) as before:
        await sign_in(before, "root", PASSWORD, SERVER_SECRET)
        await before.post(
            "/c/pe_orders/query/save",
            data={"q": json.dumps(COUNT), "name": "count_all"},
        )
        asked = await before.post(
            "/assistant/ask", data={"text": "before the restart"}
        )
        (chat_id,) = set(CHAT_ID.findall(asked.text))
        await before.post(
            "/keys/add", data={"provider": "openai", "key": SESSION_KEY}
        )
        row = await scratch_db["pe_orders"].find_one({"item": "lamp"})
        assert row is not None
        edited = await edit_inline(
            before, "pe_orders", row["_id"], {"item": "lamp-before"}
        )
        assert edited["status"] == "saved", edited
        cookie = before.cookies[session_cookie_of(before.app)]
        token = before.headers["x-csrf-token"]

    # the first panel is gone; a new one starts on the same database and secret
    async with open_admin_client(
        scratch_db, SERVER, signed_in=False, models=[Order]
    ) as after:
        after.cookies.set(session_cookie_of(after.app), cookie)
        after.headers["x-csrf-token"] = token
        home = await after.get("/")
        assert home.status_code == 200
        assert "/login" not in str(home.url)
        assert csrf_from_html(home.text) == token
        used = await after.get("/c/pe_orders/query?use=count_all")
        assert '"$count"' in unescape(used.text)
        chat = await after.get(f"/assistant/panel?chat={chat_id}")
        assert "before the restart" in chat.text
        assert "...cdef" in (await after.get("/keys")).text
        history = await after.get(f"/c/pe_orders/d/{row['_id']}?view=history")
        assert "lamp-before" in unescape(history.text)
        entries = await scratch_db[
            journal_collection("_beanie_admin")
        ].count_documents(
            {
                "security": False,
                "collection": "pe_orders",
                "action": {"$ne": "saved_save"},
            }
        )
        assert entries == 1


async def test_adm_89_a_local_restart_starts_without_chats_queries_and_keys(
    admin_models: tuple[type[Order], ...],
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    script(say("Two orders."))
    token = {"X-CSRF-Token": csrf_token(KEY)}
    async with open_admin_client(scratch_db, models=[Order]) as before:
        await before.post(
            "/c/pe_orders/query/save",
            data={"q": json.dumps(COUNT), "name": "count_all"},
            headers=token,
        )
        await before.post(
            "/assistant/ask",
            data={"text": "before the restart"},
            headers=token,
        )
        await before.post(
            "/keys/add",
            data={"provider": "openai", "key": SESSION_KEY},
            headers=token,
        )
        assert "...cdef" in (await before.get("/keys")).text
    async with open_admin_client(scratch_db, models=[Order]) as after:
        assert "count_all" not in (await after.get("/c/pe_orders/query")).text
        assert (
            "before the restart"
            not in (await after.get("/assistant/panel")).text
        )
        assert "...cdef" not in (await after.get("/keys")).text
    assert (
        await scratch_db["_beanie_admin_saved_queries"].count_documents({})
        + await scratch_db[
            journal_collection("_beanie_admin")
        ].count_documents({})
        == 0
    )


async def test_adm_64_a_person_who_loses_the_right_in_flight_writes_nothing(
    visit: Callable[..., Any],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    writer = AccessRole(
        name="writer",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=frozenset(
            {Right.READ, Right.QUERY, Right.EDIT, Right.ASSISTANT}
        ),
    )
    await accounts.create_role(writer)
    await accounts.create_user("ed", [writer.name], password=PASSWORD)
    script(
        call(
            "change",
            way="query",
            step="update",
            collection="pe_orders",
            filter={"item": "lamp"},
            update={"$set": {"item": "lamp-by-assistant"}},
            many=False,
            expected_count=1,
        ),
        say("Changed."),
    )
    root = await visit("root")
    ed = await visit("ed")
    row = await scratch_db["pe_orders"].find_one({"item": "lamp"})
    assert row is not None
    base = f"/c/pe_orders/d/{row['_id']}"

    # ed has the page open, and a change of the assistant waits
    opened = await ed.get(base)
    old = editable_fields(opened.text)["item"]["data-old"]
    await ed.post("/assistant/mode", data={"mode": "write"})
    card = await ed.post("/assistant/ask", data={"text": "rename the lamp"})
    assert "I need your approval to change" in card.text

    # root takes the write right away
    lowered = await root.post(
        "/admin/users/role", data={"name": "ed", "role": "viewer"}
    )
    assert lowered.status_code == 303

    saved = await ed.post(
        "/c/pe_orders/inline",
        json={
            "documents": [
                {
                    "id": str(row["_id"]),
                    "fields": [
                        {"name": "item", "old": old, "new": "lamp-by-ed"}
                    ],
                }
            ]
        },
        headers=token_of(ed),
    )
    assert saved.status_code == 403
    assert (
        "Change is not among the rights you hold on 'pe_orders'"
        in saved.json()["error"]
    )
    decided = await ed.post("/assistant/decide", data={"verdict": "approve"})
    assert decided.status_code == 400
    assert "This change cannot be approved any more" in decided.text
    assert [d["item"] async for d in scratch_db["pe_orders"].find()] == [
        "lamp",
        "desk",
    ]
    assert (
        await scratch_db[journal_collection("_beanie_admin")].count_documents(
            {"security": False}
        )
        == 0
    )


def _unused_render(*_: Any, **__: Any) -> Any:
    raise AssertionError("the write of an edit renders nothing")


async def test_adm_88_a_write_that_found_nothing_to_write_is_a_conflict_with_a_hint(
    visit: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    root = await visit("root")
    state = root.app.state.admin
    service = await state.ensure(None)
    pages = EditPages(state, _unused_render)
    lost = 0
    for round_ in range(40):
        made = await Order(item=f"direct-{round_}").insert()
        document = await scratch_db["pe_orders"].find_one({"_id": made.id})
        assert document is not None
        results = await asyncio.gather(
            *(
                pages.write_edit(
                    service, "pe_orders", document, {"item": name}
                )
                for name in ("by-first", "by-second")
            ),
            return_exceptions=True,
        )
        failed = [r for r in results if isinstance(r, BaseException)]
        assert len(failed) == 1, (round_, results)
        assert isinstance(failed[0], ExpectedCountError | RevisionChangedError)
        assert failed[0].beanie_hint
        lost += isinstance(failed[0], RevisionChangedError)
    assert lost >= 1
