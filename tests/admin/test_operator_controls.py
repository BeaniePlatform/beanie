"""Feature tests for admin operator controls and TOML config docs consistency."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from html.parser import HTMLParser
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.executors._config import admin_config_spec, mcp_config_spec
from beanie.fields import Sensitive
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._collection_rules import (
    KEYS as COLLECTION_RULE_KEYS,
)
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.access._journal import Journal
from beanie.platform.access._policy import Policy
from beanie.platform.access._sensitive_warning import WARNING_TEXT
from beanie.platform.access._service import DataService
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._assistant import change_tool
from beanie.platform.admin._sessions import login_csrf
from beanie.platform.explore._store import MAX_SAVED_PER_OWNER, QueryStore
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.admin import (
    KEY as START_KEY,
)
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    with_edit_log_in_database,
)
from tests.support.chat_provider import ProviderScript, call, say
from tests.support.database import init_on
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
SERVER_CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)
FORMATS_DOC = REPOSITORY / "docs" / "project" / "formats.md"
ADMIN_JS = REPOSITORY / "beanie" / "platform" / "admin" / "static" / "admin.js"
CLIENT_SENSITIVE_WARNING = WARNING_TEXT.format(
    collection="operator_clients", fields="email"
)


class OperatorInvoice(Document):
    code: str
    status: str = "open"
    memo: str = "draft"

    class Settings:
        name = "operator_invoices"


class OperatorClient(Document):
    name: str
    email: Sensitive[str]

    class Settings:
        name = "operator_clients"


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """Keep the edit log in the database so assistant writes are allowed."""
    return with_edit_log_in_database(make_client)


@pytest.fixture(autouse=True)
def _clean_provider_env(monkeypatch: Any) -> None:
    for name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def _csrf_headers() -> dict[str, str]:
    from beanie.platform.admin._security import csrf_token

    return {"X-CSRF-Token": csrf_token(START_KEY)}


async def _post(
    client: AdminClient, path: str, **form: str
) -> httpx2.Response:
    return await client.post(path, data=form, headers=_csrf_headers())


class _Node:
    """Minimal HTML element tree node for simulating htmx outerHTML + OOB swaps."""

    def __init__(
        self,
        tag: str,
        attrs: dict[str, str | None],
        parent: _Node | None = None,
    ) -> None:
        self.tag = tag
        self.attrs = attrs
        self.parent = parent
        self.children: list[_Node | str] = []

    def text(self) -> str:
        parts: list[str] = []
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            else:
                parts.append(child.text())
        return "".join(parts)

    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def find_by_id(self, element_id: str) -> _Node | None:
        if self.attrs.get("id") == element_id:
            return self
        for child in self.children:
            if isinstance(child, _Node):
                found = child.find_by_id(element_id)
                if found is not None:
                    return found
        return None

    def find_all(self, predicate: Callable[[_Node], bool]) -> list[_Node]:
        found: list[_Node] = []
        if predicate(self):
            found.append(self)
        for child in self.children:
            if isinstance(child, _Node):
                found.extend(child.find_all(predicate))
        return found


_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("__root__", {})
        self._stack: list[_Node] = [self.root]

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        node = _Node(tag, dict(attrs), parent=self._stack[-1])
        self._stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        node = _Node(tag, dict(attrs), parent=self._stack[-1])
        self._stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                break

    def handle_data(self, data: str) -> None:
        self._stack[-1].children.append(data)


def _parse_html(markup: str) -> _Node:
    builder = _TreeBuilder()
    builder.feed(markup)
    return builder.root


def _replace_node(target: _Node, replacement: _Node) -> None:
    parent = target.parent
    assert parent is not None
    idx = parent.children.index(target)
    replacement.parent = parent
    parent.children[idx] = replacement


def _apply_htmx_preview_swap(document: _Node, fragment_html: str) -> None:
    """Apply the preview element's configured htmx outerHTML + OOB swap."""
    preview_hosts = document.find_all(
        lambda node: "data-role-preview" in node.attrs
    )
    assert len(preview_hosts) == 1
    host = preview_hosts[0]
    assert host.attrs.get("hx-target") == "#role-live"
    assert host.attrs.get("hx-swap") == "outerHTML"

    fragment = _parse_html(fragment_html)
    oob_nodes = fragment.find_all(
        lambda node: node.attrs.get("hx-swap-oob") == "true"
    )
    for oob in oob_nodes:
        assert oob.parent is not None
        oob.parent.children.remove(oob)
        oob_id = oob.attrs.get("id")
        if oob_id:
            existing = document.find_by_id(oob_id)
            if existing is not None:
                _replace_node(existing, oob)

    target = document.find_by_id("role-live")
    assert target is not None, "target #role-live missing from document"
    replacements = [
        child for child in fragment.children if isinstance(child, _Node)
    ]
    assert len(replacements) == 1
    _replace_node(target, replacements[0])


def _assert_single_role_problems(document: _Node) -> _Node:
    matches = document.find_all(
        lambda node: node.attrs.get("id") == "role-problems"
    )
    assert len(matches) == 1, (
        f"Expected exactly one #role-problems element, found {len(matches)}"
    )
    return matches[0]


def _save_button(document: _Node) -> _Node:
    save_box = document.find_by_id("role-save")
    assert save_box is not None
    buttons = save_box.find_all(
        lambda node: (
            node.tag == "button" and node.attrs.get("type") == "submit"
        )
    )
    assert len(buttons) == 1
    return buttons[0]


def _chat_run_cards(html_text: str) -> list[_Node]:
    dom = _parse_html(html_text)
    return dom.find_all(lambda node: "chat-run" in node.classes())


@pytest.fixture
async def server_accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    await init_on(scratch_db, OperatorInvoice, OperatorClient)
    await OperatorInvoice(code="INV-001").insert()
    await OperatorClient(
        name="Nora", email=Sensitive("nora@example.com")
    ).insert()
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    reader = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    await accounts.create_role(reader)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    return accounts


@pytest.fixture
async def server_client(
    make_client: Callable[..., Any], server_accounts: Accounts
) -> AsyncIterator[AdminClient]:
    async with AsyncExitStack():
        client = await make_client(
            SERVER_CONFIG,
            signed_in=False,
            models=[OperatorInvoice, OperatorClient],
        )
        response = await client.post(
            "/login",
            data={"username": "root", "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert response.status_code == 303
        home = await client.get("/")
        client.headers["x-csrf-token"] = csrf_from_html(home.text)
        yield client


# ------------------------------------------------------------------ U2b-201


async def test_role_form_keeps_problem_and_warning_alerts_after_live_previews(
    server_client: AdminClient,
) -> None:
    page = await server_client.get("/admin/roles/new")
    assert page.status_code == 200
    dom = _parse_html(page.text)
    initial_box = _assert_single_role_problems(dom)
    assert CLIENT_SENSITIVE_WARNING in initial_box.text()

    # 1st preview: valid draft keeps #role-problems and full Sensitive .notice-warn.
    first_preview = await server_client.post(
        "/admin/roles/preview",
        data={
            "name": "viewers",
            "mode": "read-only",
            "collections": "all",
            "all": ["READ"],
        },
    )
    assert first_preview.status_code == 200
    _apply_htmx_preview_swap(dom, first_preview.text)

    problems_box = _assert_single_role_problems(dom)
    warns = problems_box.find_all(lambda node: "notice-warn" in node.classes())
    assert len(warns) == 1
    assert CLIENT_SENSITIVE_WARNING in warns[0].text()
    assert not problems_box.find_all(
        lambda node: node.attrs.get("role") == "alert"
    )
    assert "disabled" not in _save_button(dom).attrs

    # 2nd preview: blocking problem appears alongside the Sensitive warning.
    second_preview = await server_client.post(
        "/admin/roles/preview",
        data={
            "name": "viewers",
            "mode": "read-only",
            "collections": "all",
            "all": ["READ", "EDIT"],
        },
    )
    assert second_preview.status_code == 200
    _apply_htmx_preview_swap(dom, second_preview.text)

    problems_box = _assert_single_role_problems(dom)
    alerts = problems_box.find_all(
        lambda node: node.attrs.get("role") == "alert"
    )
    assert len(alerts) == 1
    assert (
        "Change is above the mode read-only. Raise the mode, or untick it."
        in alerts[0].text()
    )
    warns = problems_box.find_all(lambda node: "notice-warn" in node.classes())
    assert len(warns) == 1
    assert CLIENT_SENSITIVE_WARNING in warns[0].text()

    save_box = dom.find_by_id("role-save")
    assert save_box is not None
    assert "Save is off until 1 problem is fixed" in save_box.text()
    assert "disabled" in _save_button(dom).attrs

    # 3rd preview: clearing EDIT removes the alert, keeps #role-problems & warning, re-enables Save.
    third_preview = await server_client.post(
        "/admin/roles/preview",
        data={
            "name": "viewers",
            "mode": "read-only",
            "collections": "all",
            "all": ["READ"],
        },
    )
    assert third_preview.status_code == 200
    _apply_htmx_preview_swap(dom, third_preview.text)

    problems_box = _assert_single_role_problems(dom)
    assert not problems_box.find_all(
        lambda node: node.attrs.get("role") == "alert"
    )
    warns = problems_box.find_all(lambda node: "notice-warn" in node.classes())
    assert len(warns) == 1
    assert CLIENT_SENSITIVE_WARNING in warns[0].text()
    assert "disabled" not in _save_button(dom).attrs
    save_box = dom.find_by_id("role-save")
    assert save_box is not None
    assert "Save is off" not in save_box.text()


# ------------------------------------------------------------------ U2b-101


async def test_assistant_auto_mode_change_renders_summary_card_in_chat(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    await init_on(scratch_db, OperatorInvoice)
    await OperatorInvoice(code="INV-101", memo="draft").insert()

    client = await make_client(
        config=AdminConfig(
            key=START_KEY,
            collections={"operator_invoices": CollectionRules(run_hooks=True)},
        ),
        models=[OperatorInvoice],
    )
    await _post(client, "/assistant/mode", mode="auto")

    # Control: dry_run=True alone must not render a change card.
    script(
        call(
            "change",
            way="query",
            step="update",
            collection="operator_invoices",
            filter={"code": "INV-101"},
            update={"$set": {"memo": "preview-only"}},
            dry_run=True,
        ),
        say("Previewed."),
    )
    dry_resp = await _post(client, "/assistant/ask", text="preview INV-101")
    assert dry_resp.status_code == 200
    assert _chat_run_cards(dry_resp.text) == []

    # Real Auto-mode update (by query) renders exactly one change summary card.
    script(
        call(
            "change",
            way="query",
            step="update",
            collection="operator_invoices",
            filter={"code": "INV-101"},
            update={"$set": {"memo": "auto-updated"}},
        ),
        say("Done."),
    )
    response = await _post(client, "/assistant/ask", text="tidy up INV-101")
    assert response.status_code == 200
    assert "Approve and save" not in response.text

    stored = await scratch_db["operator_invoices"].find_one(
        {"code": "INV-101"}
    )
    assert stored is not None
    assert stored["memo"] == "auto-updated"

    cards = _chat_run_cards(response.text)
    assert len(cards) == 1, (
        f"Expected exactly 1 change card (no dry_run/helper cards), got {len(cards)}"
    )
    card_text = cards[0].text()
    assert "Ran a query" not in card_text
    assert "Changed" in card_text
    assert "1 document" in card_text
    assert "operator_invoices" in card_text
    assert "update" in card_text.lower()
    assert "by query" in card_text.lower()

    # Auto-mode change (by object) also renders a panel summary card.
    script(
        call(
            "change",
            way="object",
            step="change",
            collection="operator_invoices",
            filter={"code": "INV-101"},
            set={"memo": "auto-object"},
        ),
        say("Done."),
    )
    obj_resp = await _post(client, "/assistant/ask", text="update via object")
    assert obj_resp.status_code == 200
    stored_obj = await scratch_db["operator_invoices"].find_one(
        {"code": "INV-101"}
    )
    assert stored_obj is not None
    assert stored_obj["memo"] == "auto-object"
    all_cards = _chat_run_cards(obj_resp.text)
    assert len(all_cards) == 2
    obj_card_text = all_cards[1].text()
    assert "Ran a query" not in obj_card_text
    assert "Changed" in obj_card_text
    assert "1 document" in obj_card_text
    assert "operator_invoices" in obj_card_text
    assert "by object" in obj_card_text.lower()


async def test_assistant_approved_write_mode_change_renders_summary_card_in_chat(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    await init_on(scratch_db, OperatorInvoice)
    await OperatorInvoice(code="INV-151", status="open").insert()
    await OperatorInvoice(code="INV-152", status="open").insert()

    client = await make_client(models=[OperatorInvoice])
    await _post(client, "/assistant/mode", mode="write")

    script(
        call(
            "change",
            way="query",
            step="update",
            collection="operator_invoices",
            filter={"status": "open"},
            update={"$set": {"memo": "approved-ok"}},
            many=True,
        ),
        say("Done."),
    )
    proposed = await _post(
        client, "/assistant/ask", text="approve open update"
    )
    assert proposed.status_code == 200
    assert "Approve and save" in proposed.text

    call_match = re.search(r'name="call"\s+value="([^"]+)"', proposed.text)
    chat_match = re.search(r'name="chat"\s+value="([^"]+)"', proposed.text)
    assert call_match is not None
    assert chat_match is not None

    decided = await _post(
        client,
        "/assistant/decide",
        chat=chat_match.group(1),
        call=call_match.group(1),
        verdict="approve",
    )
    assert decided.status_code == 200

    changed_count = await scratch_db["operator_invoices"].count_documents(
        {"memo": "approved-ok"}
    )
    assert changed_count == 2

    cards = _chat_run_cards(decided.text)
    assert len(cards) == 1
    card_text = cards[0].text()
    assert "Ran a query" not in card_text
    assert "Changed" in card_text
    assert "2 documents" in card_text
    assert "operator_invoices" in card_text
    assert "update" in card_text.lower()


async def test_assistant_refused_approved_change_renders_refusal_card_in_chat(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    await init_on(scratch_db, OperatorInvoice)
    await OperatorInvoice(code="INV-201", status="open").insert()
    await OperatorInvoice(code="INV-202", status="open").insert()

    client = await make_client(models=[OperatorInvoice])
    await _post(client, "/assistant/mode", mode="write")

    script(
        call(
            "change",
            way="query",
            step="update",
            collection="operator_invoices",
            filter={"status": "open"},
            update={"$set": {"memo": "bulk-closed"}},
            many=True,
        ),
        say("Done."),
    )
    proposed = await _post(
        client, "/assistant/ask", text="update open invoices"
    )
    assert proposed.status_code == 200
    assert "Approve and save" in proposed.text

    call_match = re.search(r'name="call"\s+value="([^"]+)"', proposed.text)
    chat_match = re.search(r'name="chat"\s+value="([^"]+)"', proposed.text)
    assert call_match is not None
    assert chat_match is not None

    # A third matching document appears before approval so the expected_count gate refuses.
    await OperatorInvoice(code="INV-203", status="open").insert()

    decided = await _post(
        client,
        "/assistant/decide",
        chat=chat_match.group(1),
        call=call_match.group(1),
        verdict="approve",
    )
    assert decided.status_code == 200

    changed_count = await scratch_db["operator_invoices"].count_documents(
        {"memo": "bulk-closed"}
    )
    assert changed_count == 0

    cards = _chat_run_cards(decided.text)
    assert len(cards) == 1, (
        f"Expected exactly 1 refusal card, got {len(cards)}"
    )
    card_text = cards[0].text()
    assert "Ran a query" not in card_text
    assert "not changed" in card_text.lower()
    assert "operator_invoices" in card_text
    assert "update" in card_text.lower()
    assert "expected 2 matching documents" in card_text
    assert "matches 3" in card_text


async def test_change_tool_executes_without_run_state(
    scratch_db: AsyncDatabase[Any],
) -> None:
    from pydantic_ai import RunContext
    from pydantic_ai.models.test import TestModel
    from pydantic_ai.usage import RunUsage

    await init_on(scratch_db, OperatorInvoice)
    await OperatorInvoice(code="INV-299", memo="before").insert()
    service = DataService(
        scratch_db,
        policy=Policy(mode=Mode.FULL),
        models={"operator_invoices": OperatorInvoice},
        journal=Journal(scratch_db),
    )
    tool = change_tool(Toolbox(service), "auto", state=None)
    assert tool is not None
    ctx: RunContext[None] = RunContext(
        deps=None,
        model=TestModel(),
        usage=RunUsage(),
        tool_call_approved=True,
    )
    result = await tool.function(
        ctx,
        way="query",
        step="update",
        collection="operator_invoices",
        filter={"code": "INV-299"},
        update={"$set": {"memo": "after-none-state"}},
    )
    assert result["ok"] is True
    stored = await scratch_db["operator_invoices"].find_one(
        {"code": "INV-299"}
    )
    assert stored is not None
    assert stored["memo"] == "after-none-state"


# ------------------------------------------------------------------ U2b-015


def _assert_delete_form_for(
    html_text: str, expected_action: str, query_name: str
) -> None:
    dom = _parse_html(html_text)
    forms = dom.find_all(
        lambda node: (
            node.tag == "form"
            and (node.attrs.get("method") or "").lower() == "post"
            and node.attrs.get("action") == expected_action
        )
    )
    matching_forms = [
        form
        for form in forms
        if any(
            inp.tag == "input"
            and inp.attrs.get("name") == "name"
            and inp.attrs.get("value") == query_name
            for inp in form.find_all(lambda n: n.tag == "input")
        )
        and any(
            btn.tag == "button"
            and (btn.attrs.get("type") or "submit").lower() == "submit"
            for btn in form.find_all(lambda n: n.tag == "button")
        )
    ]
    assert matching_forms, (
        f"Missing POST form action={expected_action!r} with name={query_name!r} "
        "and a submit button"
    )


async def test_saved_query_limit_error_is_door_neutral_and_panel_offers_delete(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, OperatorInvoice)
    await OperatorInvoice(code="INV-301").insert()

    client = await make_client(models=[OperatorInvoice])
    query_json = '{"collection": "operator_invoices", "pipeline": []}'

    # Fill the per-owner saved-query store to MAX_SAVED_PER_OWNER through the panel.
    for index in range(MAX_SAVED_PER_OWNER):
        saved = await _post(
            client,
            "/query/save",
            q=query_json,
            name=f"saved_{index:03d}",
            description=f"note {index}",
        )
        assert saved.status_code == 303

    # Admin panel at limit: full error + door-neutral hint (no MCP-only wording).
    over_limit = await _post(
        client,
        "/query/save",
        q=query_json,
        name="one_too_many",
        description="",
    )
    assert over_limit.status_code == 400
    assert (
        f"you keep {MAX_SAVED_PER_OWNER} saved queries, the most there can be is "
        f"{MAX_SAVED_PER_OWNER}"
    ) in over_limit.text
    assert "Delete a saved query you no longer need" in over_limit.text
    assert "save under a name you already have" in over_limit.text
    assert "saved with action delete" not in over_limit.text

    # Rule 2b: MCP saved tool & QueryStore share the exact same door-neutral error + hint.
    shared_store = QueryStore()
    for index in range(MAX_SAVED_PER_OWNER):
        await shared_store.asave(
            f"saved_{index:03d}",
            {"collection": "operator_invoices", "pipeline": []},
            description=f"note {index}",
            user="local",
            owner_name="local",
            on={"operator_invoices"},
        )
    service = DataService(
        scratch_db,
        policy=Policy(mode=Mode.FULL),
        models={"operator_invoices": OperatorInvoice},
    )
    toolbox = Toolbox(
        service, store=shared_store, owner="local", owner_name="local"
    )
    mcp_over_limit = await toolbox.call(
        "saved",
        {
            "action": "save",
            "name": "one_too_many",
            "collection": "operator_invoices",
            "pipeline": [],
        },
    )
    assert mcp_over_limit["ok"] is False
    assert (
        f"you keep {MAX_SAVED_PER_OWNER} saved queries, the most there can be is "
        f"{MAX_SAVED_PER_OWNER}"
    ) in mcp_over_limit["error"]
    assert "Delete a saved query you no longer need" in mcp_over_limit["hint"]
    assert "save under a name you already have" in mcp_over_limit["hint"]
    assert "saved with action delete" not in mcp_over_limit["hint"]
    assert "Recipes" not in mcp_over_limit["hint"]

    # Panel /query page shows delete form inside .saved row, description input, and stored description.
    query_page = await client.get("/query")
    assert query_page.status_code == 200
    _assert_delete_form_for(query_page.text, "/query/delete", "saved_000")
    query_dom = _parse_html(query_page.text)
    saved_rows = query_dom.find_all(lambda node: "saved" in node.classes())
    assert saved_rows, "Saved query rows must reuse the .saved CSS class"
    assert query_dom.find_all(
        lambda node: (
            node.tag == "input" and node.attrs.get("name") == "description"
        )
    ), "Save-as form must include a description input"
    assert "note 0" in query_page.text

    # Collection query page also offers a delete form targeting its collection delete route.
    collection_query_page = await client.get("/c/operator_invoices/query")
    assert collection_query_page.status_code == 200
    _assert_delete_form_for(
        collection_query_page.text,
        "/c/operator_invoices/query/delete",
        "saved_001",
    )

    # Deleting via both /query/delete and /c/<collection>/query/delete succeeds.
    deleted_home = await _post(client, "/query/delete", name="saved_000")
    assert deleted_home.status_code == 303

    deleted_coll = await _post(
        client, "/c/operator_invoices/query/delete", name="saved_001"
    )
    assert deleted_coll.status_code == 303

    # Deleting a missing query returns 400 with error and hint.
    missing = await _post(client, "/query/delete", name="does_not_exist")
    assert missing.status_code == 400
    assert "does_not_exist" in missing.text

    after_delete = await _post(
        client,
        "/query/save",
        q=query_json,
        name="one_too_many",
        description="now fits",
    )
    assert after_delete.status_code == 303


async def test_query_page_ctrl_enter_shortcut_clicks_external_form_run_button(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, OperatorInvoice)
    client = await make_client(models=[OperatorInvoice])
    query_page = await client.get("/query")
    assert query_page.status_code == 200

    dom = _parse_html(query_page.text)
    query_form = dom.find_by_id("query-form")
    assert query_form is not None
    assert query_form.find_all(
        lambda node: node.tag == "textarea" and node.attrs.get("name") == "q"
    )
    run_buttons = dom.find_all(
        lambda node: (
            node.tag == "button"
            and node.attrs.get("form") == "query-form"
            and node.attrs.get("value") == "run"
        )
    )
    assert len(run_buttons) == 1

    node_bin = shutil.which("node")
    assert node_bin is not None
    harness = """
const fs = require("fs");
const script = fs.readFileSync(process.argv[1], "utf8");
const listeners = {};
let clicked = false;
let prevented = false;
const runButton = { click() { clicked = true; } };
const form = {
  id: "query-form",
  querySelector() { return null; },
};
const area = {
  form,
  matches(sel) { return sel === 'textarea[name="q"]'; },
};
global.window = {
  addEventListener() {},
  matchMedia() { return { matches: false }; },
  localStorage: { getItem() { return null; }, setItem() {} },
};
global.document = {
  documentElement: { setAttribute() {}, getAttribute() { return null; } },
  addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
  querySelector(sel) {
    if (sel === 'button[form="query-form"][value="run"]') return runButton;
    return null;
  },
  querySelectorAll() { return []; },
  getElementById() { return null; },
};
eval(script);
for (const fn of (listeners.keydown || [])) {
  fn({
    key: "Enter",
    ctrlKey: true,
    metaKey: false,
    target: area,
    preventDefault() { prevented = true; },
  });
}
if (!prevented || !clicked) {
  console.error("Ctrl+Enter failed:", { prevented, clicked });
  process.exit(1);
}
"""
    completed = subprocess.run(
        [node_bin, "-e", harness, str(ADMIN_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


# ------------------------------------------------------------------ U2b-016


def _extract_formats_toml_table() -> tuple[str, list[tuple[str, str, str]]]:
    text = FORMATS_DOC.read_text(encoding="utf-8")
    marker = "## Shared configuration file (`beanie.toml`)"
    start = text.index(marker)
    rest = text[start + len(marker) :]
    next_heading = rest.find("\n## ")
    section = rest if next_heading == -1 else rest[:next_heading]
    rows: list[tuple[str, str, str]] = []
    for line in section.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) != 3:
            continue
        if cells[0] == "Section" or set(cells[0]) <= {"-", ":"}:
            continue
        rows.append((cells[0], cells[1], cells[2]))
    return section, rows


def test_formats_doc_config_table_matches_toml_config_specs() -> None:
    section, rows = _extract_formats_toml_table()
    assert rows, "beanie.toml table missing from docs/project/formats.md"

    admin_spec = admin_config_spec()
    mcp_spec = mcp_config_spec()
    by_section = {
        sec.strip("`"): (applies, desc) for sec, applies, desc in rows
    }

    # Every real section in admin and mcp CONFIG_SPEC must appear in the table.
    all_sections = sorted(set(admin_spec.sections) | set(mcp_spec.sections))
    expected_sections = {f"[{name}]" for name in all_sections}
    missing = expected_sections - set(by_section)
    assert not missing, (
        f"Missing TOML sections in formats.md: {sorted(missing)}"
    )

    # Top-level keys must be documented with their exact real keys.
    top_rows = [
        (applies, desc)
        for key, (applies, desc) in by_section.items()
        if "top" in key.lower()
    ]
    assert len(top_rows) == 1, (
        "formats.md table must document top-level keys in one row"
    )
    top_applies, top_desc = top_rows[0]
    assert top_applies == "Admin & MCP"
    top_keys = set(re.findall(r"`([a-z][a-z0-9_]*)`", top_desc))
    expected_top_keys = set(admin_spec.keys) | set(mcp_spec.keys)
    assert top_keys == expected_top_keys, (
        f"Top-level keys mismatch: documented={sorted(top_keys)}, "
        f"expected={sorted(expected_top_keys)}"
    )

    # [collections.<name>] must be documented with its exact real keys.
    coll_rows = [
        (applies, desc)
        for key, (applies, desc) in by_section.items()
        if key.startswith("[collections.") and key.endswith("]")
    ]
    assert len(coll_rows) == 1, (
        "formats.md table must document [collections.<name>] tables"
    )
    coll_applies, coll_desc = coll_rows[0]
    assert coll_applies == "Admin & MCP"
    coll_keys = set(re.findall(r"`([a-z][a-z0-9_]*)`", coll_desc))
    assert coll_keys == set(COLLECTION_RULE_KEYS), (
        f"[collections.<name>] keys mismatch: documented={sorted(coll_keys)}, "
        f"expected={sorted(COLLECTION_RULE_KEYS)}"
    )

    # Every named section must have exact Applies-to and exact real keys.
    for sec_name in all_sections:
        applies, desc = by_section[f"[{sec_name}]"]
        in_admin = sec_name in admin_spec.sections
        in_mcp = sec_name in mcp_spec.sections
        expected_applies = (
            "Admin & MCP"
            if (in_admin and in_mcp)
            else ("Admin" if in_admin else "MCP")
        )
        assert applies == expected_applies, (
            f"[{sec_name}] Applies to must be {expected_applies!r}, got {applies!r}"
        )
        allowed_keys = set(admin_spec.sections.get(sec_name, ())) | set(
            mcp_spec.sections.get(sec_name, ())
        )
        documented_keys = set(re.findall(r"`([a-z][a-z0-9_]*)`", desc))
        assert documented_keys == allowed_keys, (
            f"[{sec_name}] documented keys mismatch: "
            f"extra={sorted(documented_keys - allowed_keys)}, "
            f"missing={sorted(allowed_keys - documented_keys)}"
        )

    # None of the stale false prose claims may remain.
    assert "default mode" not in by_section["[policy]"][1].lower()
    assert "transport" not in by_section["[server]"][1].lower()
    assert "model settings" not in by_section["[admin]"][1].lower()
    assert "memory" not in by_section["[admin.notebook_limits]"][1].lower()
    assert "timeout" not in by_section["[admin.notebook_limits]"][1].lower()
    assert "ca " not in by_section["[tls]"][1].lower()
    assert "tool" not in by_section["[mcp]"][1].lower()
    assert "map directly to command options" not in section.lower()
