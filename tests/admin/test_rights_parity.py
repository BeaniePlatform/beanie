"""Feature tests for sibling-path rights parity: approvals, assistant saved tool, keys, and query save."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from markupsafe import escape as html_escape
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import FunctionModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.notebook import _right as right
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._approvals import ACTIVE, WAITING, Approvals
from beanie.platform.access._journal import Actor, Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._saved_queries import (
    ServiceBacking,
    saved_queries_collection,
)
from beanie.platform.access._service import DataService
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._assistant import Assistant, Chat
from beanie.platform.admin._features import (
    ASSISTANT_HEADING,
    ASSISTANT_NOT_YOURS,
    EXPLAIN_ASSISTANT,
)
from beanie.platform.admin._keys import Secret
from beanie.platform.admin._sessions import login_csrf
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    mount_approval_pages,
    person_id,
)
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
NOW = dt.datetime.now(dt.UTC)
API_KEY = Secret("sk-ant-api-0123456789abcdef")
ENV_TAIL = "TAIL"
ENV_SECRET = f"sk-ant-env-0000000000{ENV_TAIL}"
TYPED_KEY = "sk-openai-0123456789abcdef"
BASE_RIGHTS = frozenset({Right.READ, Right.QUERY, Right.CREATE, Right.EDIT})
NOTEBOOK_GRANT_HINT = "Ask a person who holds the right to the notebook with direct database access."


class ParityOrder(Document):
    status: str = "open"
    amount: int = 1

    class Settings:
        name = "parity_orders"


class ParityInvoice(Document):
    order_status: str = "open"
    total: int = 10

    class Settings:
        name = "parity_invoices"


class ParitySecret(Document):
    label: str = "hidden"

    class Settings:
        name = "parity_secrets"


def _call(tool: str, **arguments: Any) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool, arguments)])


def _say(text: str) -> ModelResponse:
    return ModelResponse(parts=[TextPart(text)])


class ModelScript:
    """Deterministic scripted model for real-MongoDB assistant runs."""

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.seen: list[str] = []
        self.calls = 0

    def __call__(self, messages: Any, info: Any) -> ModelResponse:
        self.seen.append(json.dumps([repr(m) for m in messages]))
        self.calls += 1
        step: Any = self.steps[min(self.calls - 1, len(self.steps) - 1)]
        result: Any = step(messages) if callable(step) else step
        return result

    def model(self, *_: Any) -> FunctionModel:
        return FunctionModel(self)


def _tool_returns(chat: Chat, tool_name: str) -> list[dict[str, Any]]:
    """Extract all ToolReturnPart payloads for `tool_name` from `chat.history`."""
    results: list[dict[str, Any]] = []
    for message in chat.history:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if (
                isinstance(part, ToolReturnPart)
                and part.tool_name == tool_name
            ):
                assert isinstance(part.content, dict)
                results.append(dict(part.content))
    return results


async def _journal_entries(
    db: AsyncDatabase[Any], action: str | None = None
) -> list[dict[str, Any]]:
    query: dict[str, Any] = {"action": action} if action is not None else {}
    return [
        doc
        async for doc in db[journal_collection("_beanie_admin")]
        .find(query)
        .sort("_id", 1)
    ]


async def _saved_db_rows(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [
        doc
        async for doc in db[saved_queries_collection("_beanie_admin")]
        .find({})
        .sort("_id", 1)
    ]


def _offered_role_options(html: str) -> list[str]:
    selects = re.findall(
        r'<select[^>]*name="role"[^>]*>(.*?)</select>', html, flags=re.S
    )
    assert selects, "expected role <select> on approvals page"
    return re.findall(r'<option[^>]*value="([^"]+)"', selects[0])


async def _attach_csrf(client: Any) -> Any:
    home = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(home.text)
    return client


# =========================================================== Approvals guard


@pytest.fixture
async def approval_accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    await init_on(scratch_db, ParityOrder)
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    direct = AccessRole(
        name="direct",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=BASE_RIGHTS | frozenset({Right.NOTEBOOK}),
        notebook_login="analysts",
    )
    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=BASE_RIGHTS,
    )
    plain_approver = AccessRole(
        name="plain-approver",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=BASE_RIGHTS | frozenset({Right.APPROVE_ACCOUNTS}),
    )
    holder_approver = AccessRole(
        name="holder-approver",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=BASE_RIGHTS
        | frozenset({Right.APPROVE_ACCOUNTS, Right.NOTEBOOK}),
        notebook_login="analysts",
    )
    for role in (direct, editor, plain_approver, holder_approver):
        await accounts.create_role(role)
    await accounts.create_user(
        "plain", [plain_approver.name], password=PASSWORD
    )
    await accounts.create_user(
        "holder", [holder_approver.name], password=PASSWORD
    )
    return accounts


@pytest.fixture
async def approval_visit(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    approval_accounts: Accounts,
) -> AsyncIterator[Callable[[str], Any]]:
    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
        notebook=NotebookMode.CONTAINER,
        notebook_image="own",
        notebook_runner="http://runner.invalid",
        notebook_runner_token="r" * 40,
        notebook_gateway_token="g" * 40,
        notebook_gateway=f"{LOCALHOST}:{closed_port()}",
        notebook_logins={"analysts": False},
    )
    started: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def sign_in(name: str) -> AdminClient:
            if not started:
                client = await make_client(
                    config,
                    signed_in=False,
                    uri=server_dsn(),
                    database_name=scratch_db.name,
                    models=[ParityOrder],
                )
                mount_approval_pages(client.app)
                started.append(client)
            else:
                client = await stack.enter_async_context(
                    AdminClient(
                        transport=httpx2.ASGITransport(app=started[0].app),
                        base_url="http://testserver",
                        headers={"Host": LOCALHOST},
                    )
                )
                client.app = started[0].app
            reply = await client.post(
                "/login",
                data={"username": name, "password": PASSWORD},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert reply.status_code == 303
            home = await client.get("/")
            client.headers["x-csrf-token"] = csrf_from_html(home.text)
            return client

        yield sign_in


async def test_approver_without_notebook_right_does_not_see_notebook_role_offered(
    approval_visit: Callable[[str], Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    approvals = Approvals(scratch_db)
    await approvals.request(
        "google", "sub-offer", "waiter@corp.example", now=NOW
    )

    plain = await approval_visit("plain")
    plain_page = await plain.get("/admin/approvals")
    assert plain_page.status_code == 200
    plain_options = _offered_role_options(plain_page.text)
    assert "editor" in plain_options
    assert "plain-approver" in plain_options
    assert "direct" not in plain_options
    assert "holder-approver" not in plain_options

    holder = await approval_visit("holder")
    holder_page = await holder.get("/admin/approvals")
    assert holder_page.status_code == 200
    holder_options = _offered_role_options(holder_page.text)
    assert "editor" in holder_options
    assert "plain-approver" in holder_options
    assert "direct" in holder_options
    assert "holder-approver" in holder_options


async def test_approver_without_notebook_right_cannot_approve_into_notebook_role(
    approval_visit: Callable[[str], Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    approvals = Approvals(scratch_db)
    waiting = await approvals.request(
        "google", "sub-deny", "denied@corp.example", now=NOW
    )

    plain = await approval_visit("plain")
    done = await plain.post(
        "/admin/approvals/approve",
        data={"id": waiting.id, "role": "direct"},
    )
    assert done.status_code == 400
    assert html_escape(right.NOT_A_HOLDER) in done.text
    assert NOTEBOOK_GRANT_HINT in done.text

    still_waiting = await approvals.waiting(now=NOW)
    assert [item.id for item in still_waiting] == [waiting.id]
    assert still_waiting[0].status == WAITING
    assert await _journal_entries(scratch_db, "grant") == []
    assert await _journal_entries(scratch_db, "approve_account") == []


async def test_approver_with_notebook_right_approving_notebook_role_logs_grant(
    approval_visit: Callable[[str], Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    approvals = Approvals(scratch_db)
    waiting = await approvals.request(
        "google", "sub-allow", "granted@corp.example", now=NOW
    )

    holder = await approval_visit("holder")
    done = await holder.post(
        "/admin/approvals/approve",
        data={"id": waiting.id, "role": "direct"},
    )
    assert done.status_code == 303

    assert await approvals.waiting(now=NOW) == []
    assert await approvals.state("google", "sub-allow", now=NOW) == ACTIVE

    [approved] = await _journal_entries(scratch_db, "approve_account")
    assert approved["status"] == "done"
    assert approved["detail"]["role"] == "direct"
    assert approved["detail"]["email"] == "granted@corp.example"

    [grant] = await _journal_entries(scratch_db, "grant")
    assert grant["status"] == "done"
    assert grant["user"] == await person_id(holder, "holder")
    assert grant["detail"] == {
        "right": Right.NOTEBOOK.value,
        "kind": "user",
        "target": "granted@corp.example",
    }


async def test_approver_with_notebook_right_approving_plain_role_writes_no_grant(
    approval_visit: Callable[[str], Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    approvals = Approvals(scratch_db)
    waiting = await approvals.request(
        "google", "sub-plain", "plainuser@corp.example", now=NOW
    )

    holder = await approval_visit("holder")
    done = await holder.post(
        "/admin/approvals/approve",
        data={"id": waiting.id, "role": "editor"},
    )
    assert done.status_code == 303
    [approved] = await _journal_entries(scratch_db, "approve_account")
    assert approved["status"] == "done"
    assert approved["detail"]["role"] == "editor"
    assert await _journal_entries(scratch_db, "grant") == []


# ===================================================== Assistant saved tool


def _make_toolbox(
    db: AsyncDatabase[Any],
    store: QueryStore,
    *,
    owner: str,
    owner_name: str,
    admin: bool,
    policy: Policy | None = None,
    with_journal: bool = True,
    models: dict[str, type[Document]] | None = None,
) -> Toolbox:
    active_models = models or {"parity_orders": ParityOrder}
    service = DataService(
        db,
        policy or Policy(mode=Mode.FULL),
        models=active_models,
        journal=Journal(db) if with_journal else None,
        user=owner,
        actor=Actor(via="assistant"),
    )
    return Toolbox(
        service,
        store=store,
        models={model.__name__: model for model in active_models.values()},
        owner=owner,
        owner_name=owner_name,
        admin=admin,
    )


async def _seed_saved_queries(store: QueryStore) -> None:
    await store.asave(
        "pat-report",
        {
            "collection": "parity_orders",
            "pipeline": [{"$match": {"status": "open"}}],
        },
        "Pat original report",
        user="pat",
        owner_name="Pat",
        on={"parity_orders"},
    )
    await store.asave(
        "admin-report",
        {
            "collection": "parity_orders",
            "pipeline": [{"$match": {"status": "closed"}}],
        },
        "Admin original report",
        user="admin-user",
        owner_name="Admin",
        on={"parity_orders"},
    )


async def test_read_mode_assistant_allows_read_and_new_save_but_refuses_delete_and_overwrite(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, ParityOrder)
    store = QueryStore()
    await _seed_saved_queries(store)
    box = _make_toolbox(
        scratch_db, store, owner="admin-user", owner_name="Admin", admin=True
    )

    script = ModelScript(
        _call("saved", action="list"),
        _call("saved", action="show", name="pat-report"),
        _call(
            "saved",
            action="save",
            name="brand-new",
            collection="parity_orders",
            pipeline=[{"$limit": 2}],
        ),
        _call("saved", action="delete", name="pat-report"),
        _call(
            "saved",
            action="save",
            name="admin-report",
            collection="parity_orders",
            pipeline=[{"$limit": 1}],
        ),
        _say("Done checking."),
    )
    chat = Chat(provider="anthropic", model="test", mode="read")
    assistant = Assistant(model_factory=script.model)
    await assistant.ask(
        chat,
        "Inspect saved queries",
        toolbox=box,
        visible={"parity_orders": "/c/parity_orders/analysis"},
        key=API_KEY,
    )

    returns = _tool_returns(chat, "saved")
    assert len(returns) == 5

    # 1. list succeeds
    assert returns[0]["ok"] is True
    listed = {item["name"] for item in returns[0]["queries"]}
    assert {"pat-report", "admin-report"} <= listed

    # 2. show succeeds
    assert returns[1]["ok"] is True
    assert returns[1]["query"]["pipeline"] == [{"$match": {"status": "open"}}]

    # 3. brand-new save in Read mode succeeds (per docs/batteries/admin-assistant.md)
    assert returns[2]["ok"] is True
    assert returns[2]["saved_as"] == "brand-new"

    # 4. delete in Read mode is explicitly refused with error + hint
    assert returns[3]["ok"] is False
    assert "read" in str(returns[3].get("error", "")).lower()
    assert str(returns[3].get("hint", "")).strip()

    # 5. overwrite of existing saved query in Read mode is explicitly refused
    assert returns[4]["ok"] is False
    assert "read" in str(returns[4].get("error", "")).lower()
    assert str(returns[4].get("hint", "")).strip()

    # Store state: pat-report and admin-report untouched, brand-new saved
    pat_entry = store.describe(
        "pat-report", user="pat", admin=False, on={"parity_orders"}
    )
    assert pat_entry["query"]["pipeline"] == [{"$match": {"status": "open"}}]

    admin_entry = store.describe(
        "admin-report", user="admin-user", admin=True, on={"parity_orders"}
    )
    assert admin_entry["query"]["pipeline"] == [
        {"$match": {"status": "closed"}}
    ]

    created = store.describe(
        "brand-new", user="admin-user", admin=True, on={"parity_orders"}
    )
    assert created["query"]["pipeline"] == [{"$limit": 2}]
    assert chat.pending is None


async def test_write_mode_assistant_saved_delete_requires_approval_and_logs(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, ParityOrder)
    store = QueryStore()
    await _seed_saved_queries(store)
    box = _make_toolbox(
        scratch_db, store, owner="admin-user", owner_name="Admin", admin=True
    )
    visible = {"parity_orders": "/c/parity_orders/analysis"}

    # Refusing the approval card keeps pat's saved query untouched
    refuse_script = ModelScript(
        _call("saved", action="delete", name="pat-report"),
        _say("Kept it."),
    )
    chat_refuse = Chat(provider="anthropic", model="test", mode="write")
    assistant_refuse = Assistant(model_factory=refuse_script.model)
    await assistant_refuse.ask(
        chat_refuse,
        "Delete pat-report",
        toolbox=box,
        visible=visible,
        key=API_KEY,
    )
    assert chat_refuse.pending is not None
    assert "pat-report" in json.dumps(chat_refuse.pending.summary)
    assert "delete" in json.dumps(chat_refuse.pending.summary).lower()
    assert chat_refuse.pending.preview
    assert "pat-report" in {
        row["name"]
        for row in store.entries(user="pat", admin=False, on={"parity_orders"})
    }

    await assistant_refuse.decide(
        chat_refuse, False, toolbox=box, visible=visible, key=API_KEY
    )
    assert "pat-report" in {
        row["name"]
        for row in store.entries(user="pat", admin=False, on={"parity_orders"})
    }
    assert await _journal_entries(scratch_db) == []

    # Approving the approval card deletes the query and writes an edit-log entry
    approve_script = ModelScript(
        _call("saved", action="delete", name="pat-report"),
        _say("Deleted it."),
    )
    chat_approve = Chat(provider="anthropic", model="test", mode="write")
    assistant_approve = Assistant(model_factory=approve_script.model)
    await assistant_approve.ask(
        chat_approve,
        "Delete pat-report",
        toolbox=box,
        visible=visible,
        key=API_KEY,
    )
    assert chat_approve.pending is not None
    assert "pat-report" in json.dumps(chat_approve.pending.summary)
    await assistant_approve.decide(
        chat_approve, True, toolbox=box, visible=visible, key=API_KEY
    )
    assert "pat-report" not in {
        row["name"]
        for row in store.entries(user="pat", admin=False, on={"parity_orders"})
    }
    [entry] = await _journal_entries(scratch_db, "saved_delete")
    assert entry["status"] == "done"
    assert entry["user"] == "admin-user"
    assert entry["detail"]["name"] == "pat-report"
    assert entry["detail"]["owner"] == "pat"


async def test_write_mode_assistant_saved_overwrite_requires_approval_logs_and_ownership(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, ParityOrder)
    store = QueryStore()
    await _seed_saved_queries(store)
    visible = {"parity_orders": "/c/parity_orders/analysis"}

    # Non-admin owner overwriting their own query needs approval first and logs
    pat_box = _make_toolbox(
        scratch_db, store, owner="pat", owner_name="Pat", admin=False
    )
    overwrite_script = ModelScript(
        _call(
            "saved",
            action="save",
            name="pat-report",
            collection="parity_orders",
            pipeline=[{"$limit": 5}],
        ),
        _say("Updated."),
    )
    chat = Chat(provider="anthropic", model="test", mode="write")
    assistant = Assistant(model_factory=overwrite_script.model)
    await assistant.ask(
        chat,
        "Update pat-report",
        toolbox=pat_box,
        visible=visible,
        key=API_KEY,
    )
    assert chat.pending is not None
    assert "pat-report" in json.dumps(chat.pending.summary)
    assert chat.pending.preview
    before = store.describe(
        "pat-report", user="pat", admin=False, on={"parity_orders"}
    )
    assert before["query"]["pipeline"] == [{"$match": {"status": "open"}}]

    await assistant.decide(
        chat, True, toolbox=pat_box, visible=visible, key=API_KEY
    )
    after = store.describe(
        "pat-report", user="pat", admin=False, on={"parity_orders"}
    )
    assert after["query"]["pipeline"] == [{"$limit": 5}]
    [overwrite_log] = await _journal_entries(scratch_db, "saved_save")
    assert overwrite_log["status"] == "done"
    assert overwrite_log["user"] == "pat"
    assert overwrite_log["detail"]["name"] == "pat-report"

    # Admin saving under another user's query name creates admin's own query
    # without touching pat's query (Rule 2b parity with QueryStore.asave)
    admin_box = _make_toolbox(
        scratch_db, store, owner="admin-user", owner_name="Admin", admin=True
    )
    admin_save = await admin_box.call(
        "saved",
        {
            "action": "save",
            "name": "pat-report",
            "collection": "parity_orders",
            "pipeline": [{"$limit": 9}],
        },
    )
    assert admin_save["ok"] is True
    assert store.describe(
        "pat-report", user="pat", admin=False, on={"parity_orders"}
    )["query"]["pipeline"] == [{"$limit": 5}]
    assert store.describe(
        "pat-report", user="admin-user", admin=False, on={"parity_orders"}
    )["query"]["pipeline"] == [{"$limit": 9}]

    # Non-admin other user cannot delete pat's saved query
    other_box = _make_toolbox(
        scratch_db, store, owner="other", owner_name="Other", admin=False
    )
    other_script = ModelScript(
        _call("saved", action="delete", name="pat-report"),
        _say("Could not delete."),
    )
    other_chat = Chat(provider="anthropic", model="test", mode="write")
    other_assistant = Assistant(model_factory=other_script.model)
    await other_assistant.ask(
        other_chat,
        "Delete pat-report",
        toolbox=other_box,
        visible=visible,
        key=API_KEY,
    )
    assert other_chat.pending is not None
    await other_assistant.decide(
        other_chat, True, toolbox=other_box, visible=visible, key=API_KEY
    )
    other_returns = _tool_returns(other_chat, "saved")
    assert len(other_returns) == 1
    assert other_returns[0]["ok"] is False
    assert "no saved query 'pat-report'" in str(
        other_returns[0].get("error", "")
    )
    assert str(other_returns[0].get("hint", "")).strip()
    assert store.describe(
        "pat-report", user="pat", admin=False, on={"parity_orders"}
    )["query"]["pipeline"] == [{"$limit": 5}]
    assert [
        entry
        for entry in await _journal_entries(scratch_db, "saved_delete")
        if entry["user"] == "other" and entry["status"] == "done"
    ] == []


async def test_auto_mode_and_unlogged_history_still_guard_saved_mutations(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, ParityOrder)
    store = QueryStore()
    await _seed_saved_queries(store)
    visible = {"parity_orders": "/c/parity_orders/analysis"}

    # Auto mode: deleting a saved query is permanent, so it waits for the person
    auto_box = _make_toolbox(
        scratch_db, store, owner="admin-user", owner_name="Admin", admin=True
    )
    auto_script = ModelScript(
        _call("saved", action="delete", name="pat-report"),
        _say("Waiting."),
    )
    auto_chat = Chat(provider="anthropic", model="test", mode="auto")
    auto_assistant = Assistant(model_factory=auto_script.model)
    await auto_assistant.ask(
        auto_chat,
        "Delete pat-report in auto mode",
        toolbox=auto_box,
        visible=visible,
        key=API_KEY,
    )
    assert auto_chat.pending is not None
    assert "pat-report" in json.dumps(auto_chat.pending.summary)
    assert "pat-report" in {
        row["name"]
        for row in store.entries(user="pat", admin=False, on={"parity_orders"})
    }

    # Without an edit log (history=False), delete/overwrite in write mode is refused
    unlogged_box = _make_toolbox(
        scratch_db,
        store,
        owner="admin-user",
        owner_name="Admin",
        admin=True,
        with_journal=False,
    )
    unlogged_script = ModelScript(
        _call("saved", action="delete", name="pat-report"),
        _call(
            "saved",
            action="save",
            name="admin-report",
            collection="parity_orders",
            pipeline=[{"$limit": 3}],
        ),
        _say("Blocked without history."),
    )
    unlogged_chat = Chat(provider="anthropic", model="test", mode="write")
    unlogged_assistant = Assistant(model_factory=unlogged_script.model)
    await unlogged_assistant.ask(
        unlogged_chat,
        "Mutate without journal",
        toolbox=unlogged_box,
        visible=visible,
        key=API_KEY,
    )
    unlogged_returns = _tool_returns(unlogged_chat, "saved")
    assert len(unlogged_returns) == 2
    for reply in unlogged_returns:
        assert reply["ok"] is False
        assert str(reply.get("error", "")).strip()
        assert str(reply.get("hint", "")).strip()
    assert store.describe(
        "pat-report", user="pat", admin=False, on={"parity_orders"}
    )["query"]["pipeline"] == [{"$match": {"status": "open"}}]
    assert store.describe(
        "admin-report", user="admin-user", admin=True, on={"parity_orders"}
    )["query"]["pipeline"] == [{"$match": {"status": "closed"}}]


async def test_fresh_backed_store_refreshes_before_saved_overwrite_and_change_approval_still_works(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, ParityOrder)
    await scratch_db["parity_orders"].insert_one(
        {"status": "open", "amount": 5}
    )
    backing = ServiceBacking(scratch_db)
    writer_store = QueryStore(backing=backing)
    await writer_store.asave(
        "shared-report",
        {
            "collection": "parity_orders",
            "pipeline": [{"$match": {"status": "open"}}],
        },
        "Saved in another session",
        user="pat",
        owner_name="Pat",
        on={"parity_orders"},
    )

    # Fresh QueryStore (unloaded in memory) backed by MongoDB must refresh first
    fresh_store = QueryStore(backing=backing)
    fresh_box = _make_toolbox(
        scratch_db, fresh_store, owner="pat", owner_name="Pat", admin=False
    )
    visible = {"parity_orders": "/c/parity_orders/analysis"}

    # Read mode must refuse overwrite even when fresh_store has not loaded yet
    read_script = ModelScript(
        _call(
            "saved",
            action="save",
            name="shared-report",
            collection="parity_orders",
            pipeline=[{"$limit": 1}],
        ),
        _say("Refused."),
    )
    read_chat = Chat(provider="anthropic", model="test", mode="read")
    await Assistant(model_factory=read_script.model).ask(
        read_chat,
        "Overwrite shared-report",
        toolbox=fresh_box,
        visible=visible,
        key=API_KEY,
    )
    read_returns = _tool_returns(read_chat, "saved")
    assert len(read_returns) == 1
    assert read_returns[0]["ok"] is False
    assert "read" in str(read_returns[0].get("error", "")).lower()

    # Write mode must still produce normal approval cards for `change` tool calls
    change_script = ModelScript(
        _call(
            "change",
            way="query",
            step="update",
            collection="parity_orders",
            filter={"status": "open"},
            update={"$set": {"status": "done"}},
            many=True,
            expected_count=1,
        ),
        _say("Waiting for change approval."),
    )
    change_chat = Chat(provider="anthropic", model="test", mode="write")
    await Assistant(model_factory=change_script.model).ask(
        change_chat,
        "Mark open order done",
        toolbox=fresh_box,
        visible=visible,
        key=API_KEY,
    )
    assert change_chat.pending is not None
    assert change_chat.pending.summary["step"] == "update"
    assert change_chat.pending.summary["collection"] == "parity_orders"


# ============================================================ Keys route gate


async def test_keys_routes_and_nav_enforce_assistant_availability_and_right(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
    monkeypatch: Any,
) -> None:
    await init_on(scratch_db, ParityOrder)
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_SECRET)

    view_only = Principal(
        name="viewer",
        user_id="u-viewer",
        roles=(
            AccessRole(
                name="view-only",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights=frozenset({Right.READ}),
            ),
        ),
    )

    # Case A: assistant is off in config, user has no Right.ASSISTANT
    off_client = await _attach_csrf(
        await make_embedded_client(
            config_options={"assistant": False},
            person=view_only,
            models=[ParityOrder],
        )
    )
    home_off = await off_client.get("/")
    assert 'href="/keys"' not in home_off.text
    assert (await off_client.get("/assistant/panel")).status_code == 403

    keys_off = await off_client.get("/keys")
    assert keys_off.status_code == 403
    assert ASSISTANT_HEADING in keys_off.text
    assert EXPLAIN_ASSISTANT[RunMode.EMBEDDED] in keys_off.text
    assert "ANTHROPIC_API_KEY" not in keys_off.text
    assert ENV_TAIL not in keys_off.text

    add_off = await off_client.post(
        "/keys/add", data={"provider": "openai", "key": TYPED_KEY}
    )
    assert add_off.status_code == 403
    assert ASSISTANT_HEADING in add_off.text
    assert EXPLAIN_ASSISTANT[RunMode.EMBEDDED] in add_off.text

    del_off = await off_client.post(
        "/keys/delete", data={"provider": "openai"}
    )
    assert del_off.status_code == 403
    assert ASSISTANT_HEADING in del_off.text
    assert await _journal_entries(scratch_db, "key.add") == []
    assert await _journal_entries(scratch_db, "key.delete") == []

    # Case B: assistant is on, but user lacks Right.ASSISTANT
    no_right_client = await _attach_csrf(
        await make_embedded_client(
            config_options={"assistant": True},
            person=view_only,
            models=[ParityOrder],
        )
    )
    home_no_right = await no_right_client.get("/")
    assert 'href="/keys"' not in home_no_right.text
    assert (await no_right_client.get("/assistant/panel")).status_code == 403

    keys_no_right = await no_right_client.get("/keys")
    assert keys_no_right.status_code == 403
    assert ASSISTANT_HEADING in keys_no_right.text
    assert ASSISTANT_NOT_YOURS in keys_no_right.text
    assert "ANTHROPIC_API_KEY" not in keys_no_right.text
    assert ENV_TAIL not in keys_no_right.text

    add_no_right = await no_right_client.post(
        "/keys/add", data={"provider": "openai", "key": TYPED_KEY}
    )
    assert add_no_right.status_code == 403
    assert ASSISTANT_NOT_YOURS in add_no_right.text

    del_no_right = await no_right_client.post(
        "/keys/delete", data={"provider": "openai"}
    )
    assert del_no_right.status_code == 403
    assert ASSISTANT_NOT_YOURS in del_no_right.text
    assert await _journal_entries(scratch_db, "key.add") == []
    assert await _journal_entries(scratch_db, "key.delete") == []
    assert await scratch_db["_beanie_admin_keys"].count_documents({}) == 0

    # Case C: assistant is on AND user holds Right.ASSISTANT (GET + add + delete)
    with_right = Principal(
        name="helper",
        user_id="u-helper",
        roles=(
            AccessRole(
                name="with-assistant",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights=frozenset({Right.READ, Right.ASSISTANT}),
            ),
        ),
    )
    ok_client = await _attach_csrf(
        await make_embedded_client(
            config_options={"assistant": True, "secure_cookies": False},
            person=with_right,
            models=[ParityOrder],
        )
    )
    home_ok = await ok_client.get("/")
    assert 'href="/keys"' in home_ok.text

    keys_ok = await ok_client.get("/keys")
    assert keys_ok.status_code == 200
    assert "ANTHROPIC_API_KEY" in keys_ok.text
    assert f"...{ENV_TAIL}" in keys_ok.text

    added = await ok_client.post(
        "/keys/add", data={"provider": "openai", "key": TYPED_KEY}
    )
    assert added.status_code == 303
    assert f"...{TYPED_KEY[-4:]}" in (await ok_client.get("/keys")).text
    assert len(await _journal_entries(scratch_db, "key.add")) == 1

    deleted = await ok_client.post("/keys/delete", data={"provider": "openai"})
    assert deleted.status_code == 303
    assert f"...{TYPED_KEY[-4:]}" not in (await ok_client.get("/keys")).text
    assert len(await _journal_entries(scratch_db, "key.delete")) == 1


# ===================================================== Saved-query Right.QUERY


async def test_view_only_role_without_query_right_cannot_save_queries(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    await init_on(scratch_db, ParityOrder)
    await scratch_db["parity_orders"].insert_one(
        {"status": "open", "amount": 5}
    )

    view_only_role = AccessRole(
        name="view-only",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ}),
    )
    client = await _attach_csrf(
        await make_embedded_client(
            person=Principal(
                name="viewer", user_id="u-viewer", roles=(view_only_role,)
            ),
            models=[ParityOrder],
        )
    )
    expected_msg = "Query is not among the rights you hold on 'parity_orders'"
    expected_hint = "Your rights here: View. Ask for the missing right."
    query_json = json.dumps(
        {"collection": "parity_orders", "pipeline": [{"$limit": 1}]}
    )

    # 1. Admin Analysis save must refuse with 400 + exact PolicyError message & hint
    save_analysis = await client.post(
        "/c/parity_orders/analysis/save",
        data={"name": "mine", "s": "group|status|n=count"},
    )
    assert save_analysis.status_code == 400
    assert html_escape(expected_msg) in save_analysis.text
    assert expected_hint in save_analysis.text

    # 2. Admin collection Query save must refuse with 400 + exact message & hint
    save_query = await client.post(
        "/c/parity_orders/query/save",
        data={"name": "mine-q", "q": query_json},
    )
    assert save_query.status_code == 400
    assert html_escape(expected_msg) in save_query.text
    assert expected_hint in save_query.text

    # 3. Admin home /query/save must refuse with 400 + exact message & hint
    save_home = await client.post(
        "/query/save",
        data={"name": "mine-home", "q": query_json},
    )
    assert save_home.status_code == 400
    assert html_escape(expected_msg) in save_home.text
    assert expected_hint in save_home.text

    # Admin saved-query backing store must remain completely empty
    assert await _saved_db_rows(scratch_db) == []

    # 4. MCP saved(action="save") must enforce the exact same rule (Rule 2b)
    store = QueryStore()
    box = _make_toolbox(
        scratch_db,
        store,
        owner="viewer",
        owner_name="viewer",
        admin=False,
        policy=Policy(mode=Mode.READ_ONLY, person=effective([view_only_role])),
    )
    mcp_save = await box.call(
        "saved",
        {
            "action": "save",
            "name": "mine-mcp",
            "collection": "parity_orders",
            "pipeline": [{"$limit": 1}],
        },
    )
    assert mcp_save["ok"] is False
    assert expected_msg in str(mcp_save.get("error", ""))
    assert expected_hint in str(mcp_save.get("hint", ""))
    assert (
        store.entries(user="viewer", admin=False, on={"parity_orders"}) == []
    )


async def test_collection_scoped_query_right_enforced_across_admin_and_mcp(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    await init_on(scratch_db, ParityOrder, ParityInvoice, ParitySecret)
    await scratch_db["parity_orders"].insert_one(
        {"status": "open", "amount": 5}
    )
    await scratch_db["parity_invoices"].insert_one(
        {"order_status": "open", "total": 10}
    )

    scoped_roles = (
        AccessRole(
            name="invoices-querier",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("parity_invoices"),),
            rights=frozenset({Right.READ, Right.QUERY}),
        ),
        AccessRole(
            name="orders-viewer",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("parity_orders"),),
            rights=frozenset({Right.READ}),
        ),
    )
    client = await _attach_csrf(
        await make_embedded_client(
            person=Principal(
                name="scoped", user_id="u-scoped", roles=scoped_roles
            ),
            models=[ParityOrder, ParityInvoice, ParitySecret],
        )
    )

    # Target with Right.QUERY succeeds and persists
    ok_save = await client.post(
        "/c/parity_invoices/analysis/save",
        data={"name": "inv-summary", "s": "group|order_status|n=count"},
    )
    assert ok_save.status_code == 303
    assert [row["name"] for row in await _saved_db_rows(scratch_db)] == [
        "inv-summary"
    ]

    # Target with only Right.READ is refused (Admin analysis + query + MCP)
    denied_msg = "Query is not among the rights you hold on 'parity_orders'"
    denied_hint = "Your rights here: View. Ask for the missing right."
    denied_analysis = await client.post(
        "/c/parity_orders/analysis/save",
        data={"name": "ord-summary", "s": "group|status|n=count"},
    )
    assert denied_analysis.status_code == 400
    assert html_escape(denied_msg) in denied_analysis.text
    assert denied_hint in denied_analysis.text

    # Query targeting invoices that joins unreadable parity_secrets is refused
    denied_join = await client.post(
        "/query/save",
        data={
            "name": "inv-secret-join",
            "q": json.dumps(
                {
                    "collection": "parity_invoices",
                    "pipeline": [
                        {
                            "$lookup": {
                                "from": "parity_secrets",
                                "localField": "order_status",
                                "foreignField": "label",
                                "as": "sec",
                            }
                        }
                    ],
                }
            ),
        },
    )
    assert denied_join.status_code == 400
    assert [row["name"] for row in await _saved_db_rows(scratch_db)] == [
        "inv-summary"
    ]

    # MCP enforces the exact same collection-scoped Right.QUERY check
    store = QueryStore()
    box = _make_toolbox(
        scratch_db,
        store,
        owner="scoped",
        owner_name="scoped",
        admin=False,
        policy=Policy(mode=Mode.READ_ONLY, person=effective(scoped_roles)),
        models={
            "parity_orders": ParityOrder,
            "parity_invoices": ParityInvoice,
            "parity_secrets": ParitySecret,
        },
    )
    mcp_ok = await box.call(
        "saved",
        {
            "action": "save",
            "name": "inv-mcp",
            "collection": "parity_invoices",
            "pipeline": [{"$limit": 1}],
        },
    )
    assert mcp_ok["ok"] is True

    mcp_denied = await box.call(
        "saved",
        {
            "action": "save",
            "name": "ord-mcp",
            "collection": "parity_orders",
            "pipeline": [{"$limit": 1}],
        },
    )
    assert mcp_denied["ok"] is False
    assert denied_msg in str(mcp_denied.get("error", ""))
    assert denied_hint in str(mcp_denied.get("hint", ""))
    assert [
        row["name"]
        for row in store.entries(
            user="scoped",
            admin=False,
            on={"parity_invoices", "parity_orders"},
        )
    ] == ["inv-mcp"]


async def test_role_with_query_right_can_save_analysis_query_and_mcp_saved(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    await init_on(scratch_db, ParityOrder)
    await scratch_db["parity_orders"].insert_one(
        {"status": "open", "amount": 5}
    )

    query_role = AccessRole(
        name="querier",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    client = await _attach_csrf(
        await make_embedded_client(
            person=Principal(
                name="analyst", user_id="u-analyst", roles=(query_role,)
            ),
            models=[ParityOrder],
        )
    )
    query_json = json.dumps(
        {"collection": "parity_orders", "pipeline": [{"$limit": 1}]}
    )

    save_analysis = await client.post(
        "/c/parity_orders/analysis/save",
        data={"name": "by-status", "s": "group|status|n=count"},
    )
    assert save_analysis.status_code == 303

    save_query = await client.post(
        "/c/parity_orders/query/save",
        data={"name": "by-query", "q": query_json},
    )
    assert save_query.status_code == 303

    save_home = await client.post(
        "/query/save",
        data={"name": "by-home", "q": query_json},
    )
    assert save_home.status_code == 303

    assert {row["name"] for row in await _saved_db_rows(scratch_db)} == {
        "by-status",
        "by-query",
        "by-home",
    }

    store = QueryStore()
    box = _make_toolbox(
        scratch_db,
        store,
        owner="analyst",
        owner_name="analyst",
        admin=False,
        policy=Policy(mode=Mode.READ_ONLY, person=effective([query_role])),
    )
    mcp_save = await box.call(
        "saved",
        {
            "action": "save",
            "name": "by-status-mcp",
            "collection": "parity_orders",
            "pipeline": [{"$limit": 1}],
        },
    )
    assert mcp_save["ok"] is True
    assert [
        row["name"]
        for row in store.entries(
            user="analyst", admin=False, on={"parity_orders"}
        )
    ] == ["by-status-mcp"]
