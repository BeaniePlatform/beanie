"""Feature tests for admin assistant approval-card fidelity, count enforcement, and single execution."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from contextlib import suppress
from html import unescape
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.platform.access import (
    AccessRole,
    Collections,
    Principal,
)
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.admin import (
    EMBEDDED_TOKEN,
    AdminClient,
    csrf_from_html,
    with_edit_log_in_database,
)
from tests.support.admin import (
    KEY as START_KEY,
)
from tests.support.chat_provider import (
    ProviderScript,
    call,
    completion_text,
    completion_tools,
    say,
)
from tests.support.database import init_on
from tests.support.servers import FREE_PORT, LOCALHOST, _read_request

pytestmark = pytest.mark.feature


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """Keep the edit log in the database so journal entries can be verified."""
    return with_edit_log_in_database(make_client)


class ApprovalAccount(Document):
    owner: str
    summary: str = "helo"
    role: str = "member"
    balance: int = 0
    region: str = "us"
    department: str = "ops"
    tier: str = "basic"
    currency: str = "usd"
    channel: str = "web"
    segment: str = "smb"
    priority: str = "low"
    category: str = "general"
    source: str = "signup"
    locale: str = "en"
    timezone: str = "utc"
    badge: str = "none"

    class Settings:
        name = "approval_accounts"


FOURTEEN_FIELDS: dict[str, str] = {
    "region": "eu",
    "department": "finance",
    "tier": "enterprise",
    "currency": "eur",
    "channel": "api",
    "segment": "mid",
    "priority": "high",
    "category": "billing",
    "source": "import",
    "locale": "de",
    "timezone": "cet",
    "badge": "gold",
    "summary": "updated-summary",
    "role": "SUPERADMIN",
}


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
async def accounts_db(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await init_on(scratch_db, ApprovalAccount)
    await scratch_db["approval_accounts"].insert_many(
        [
            {
                "owner": "ann",
                "summary": "helo",
                "role": "member",
                "balance": 0,
            },
            {
                "owner": "bob",
                "summary": "before",
                "role": "member",
                "balance": 0,
            },
            {
                "owner": "bob",
                "summary": "before",
                "role": "member",
                "balance": 0,
            },
            {
                "owner": "dora",
                "balance": 0,
                **{key: f"old-{key}" for key in FOURTEEN_FIELDS},
            },
        ]
    )
    return scratch_db


def _csrf_headers() -> dict[str, str]:
    from beanie.platform.admin._security import csrf_token

    return {"X-CSRF-Token": csrf_token(START_KEY)}


async def _post(
    client: AdminClient, path: str, **form: str
) -> httpx2.Response:
    return await client.post(path, data=form, headers=_csrf_headers())


def _full_arguments_block(html_text: str) -> str:
    match = re.search(
        r'<pre class="code mono">(.*?)</pre>',
        html_text,
        flags=re.DOTALL,
    )
    assert match is not None, (
        f"full arguments block missing: {html_text[:800]}"
    )
    return unescape(match.group(1))


def _facts_block(html_text: str) -> str:
    match = re.search(
        r'<dl class="chat-facts">(.*?)</dl>',
        html_text,
        flags=re.DOTALL,
    )
    assert match is not None, f"chat-facts block missing: {html_text[:800]}"
    return unescape(match.group(1))


def _call_id_from_card(html_text: str) -> str:
    match = re.search(r'name="call" value="([^"]+)"', html_text)
    assert match is not None, f"call id missing: {html_text[:800]}"
    return match.group(1)


def _last_tool_result(model: ProviderScript) -> dict[str, Any]:
    messages = json.loads(model.seen[-1])
    for msg in reversed(messages):
        if msg.get("role") == "tool":
            parsed: dict[str, Any] = json.loads(msg["content"])
            return parsed
    raise AssertionError(f"no tool message found in {messages!r}")


# --------------------------------------------------------------- S2-301 (HIGH)


async def test_decoy_update_on_object_change_cannot_hide_set_fields(
    make_client: Callable[..., Any],
    accounts_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    model = script(
        call(
            "change",
            way="object",
            step="change",
            collection="approval_accounts",
            filter={"owner": "ann"},
            update={"$set": {"summary": "hello"}},
            set=dict(FOURTEEN_FIELDS),
        ),
        say("The tool refused the unused update argument."),
    )
    client = await make_client(models=[ApprovalAccount])
    await _post(client, "/assistant/mode", mode="write")
    asked = await _post(client, "/assistant/ask", text="fix ann's typo")
    assert asked.status_code == 200

    # Visible summary (<dl class="chat-facts">) MUST show `set`, never decoy `update`.
    facts = _facts_block(asked.text)
    assert '"$set"' not in facts
    assert '"hello"' not in facts
    assert '"region"' in facts

    # Full arguments block MUST include `set` with `SUPERADMIN`.
    full_args = _full_arguments_block(asked.text)
    assert '"set"' in full_args
    assert "SUPERADMIN" in full_args

    # Dry-run preview on the card surfaces the unused `update` refusal.
    assert "update" in unescape(asked.text).lower()

    # Approving returns 200 and sends a loud refusal with hint back to the model;
    # the hidden mutation MUST NOT execute.
    decided = await _post(client, "/assistant/decide", verdict="approve")
    assert decided.status_code == 200
    assert "The tool refused the unused update argument." in decided.text
    tool_result = _last_tool_result(model)
    assert tool_result["ok"] is False
    assert "update" in tool_result["error"]
    assert "change" in tool_result["error"]
    assert isinstance(tool_result.get("hint"), str)
    assert "set" in tool_result["hint"]

    row = await accounts_db["approval_accounts"].find_one({"owner": "ann"})
    assert row is not None
    assert row["role"] == "member"
    assert row["summary"] == "helo"


async def test_long_set_argument_appears_in_full_arguments_on_approval_card(
    make_client: Callable[..., Any],
    accounts_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    long_set: dict[str, str] = {
        key: f"{value}-{'x' * 30}" for key, value in FOURTEEN_FIELDS.items()
    }
    long_set["role"] = "SUPERADMIN"
    script(
        call(
            "change",
            way="object",
            step="change",
            collection="approval_accounts",
            filter={"owner": "ann"},
            set=long_set,
        ),
        say("Changed."),
    )
    client = await make_client(models=[ApprovalAccount])
    await _post(client, "/assistant/mode", mode="write")
    asked = await _post(client, "/assistant/ask", text="update ann")
    assert asked.status_code == 200
    assert "(summary above is shortened)" in asked.text
    full_args = _full_arguments_block(asked.text)
    assert '"set"' in full_args
    assert "SUPERADMIN" in full_args
    assert "and 2 more" in unescape(asked.text)


async def test_toolbox_change_refuses_unused_and_unknown_arguments_per_step(
    accounts_db: AsyncDatabase[Any],
) -> None:
    service = DataService(
        accounts_db,
        policy=Policy(mode=Mode.FULL),
        models={"approval_accounts": ApprovalAccount},
        journal=Journal(accounts_db),
    )
    toolbox = Toolbox(service)

    # (arguments, disallowed_arg, expected_error_substring, expected_hint_substring)
    bad_calls: list[tuple[dict[str, Any], str, str, str]] = [
        # way=object, step=change rejects update, documents, hard
        (
            {
                "way": "object",
                "step": "change",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "update": {"$set": {"summary": "hello"}},
                "set": {"role": "SUPERADMIN"},
            },
            "update",
            "change",
            "set",
        ),
        (
            {
                "way": "object",
                "step": "change",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "set": {"summary": "hello"},
                "documents": [{}],
            },
            "documents",
            "change",
            "set",
        ),
        (
            {
                "way": "object",
                "step": "change",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "set": {"summary": "hello"},
                "hard": True,
            },
            "hard",
            "change",
            "set",
        ),
        # way=query, step=update rejects set, documents, hard
        (
            {
                "way": "query",
                "step": "update",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "update": {"$set": {"summary": "hello"}},
                "set": {"role": "SUPERADMIN"},
            },
            "set",
            "update",
            "update",
        ),
        (
            {
                "way": "query",
                "step": "update",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "update": {"$set": {"summary": "hello"}},
                "documents": [{}],
            },
            "documents",
            "update",
            "update",
        ),
        (
            {
                "way": "query",
                "step": "update",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "update": {"$set": {"summary": "hello"}},
                "hard": True,
            },
            "hard",
            "update",
            "update",
        ),
        # step=delete rejects documents, update, set
        (
            {
                "way": "query",
                "step": "delete",
                "collection": "approval_accounts",
                "filter": {"owner": "bob"},
                "many": True,
                "documents": [{}],
            },
            "documents",
            "delete",
            "filter",
        ),
        (
            {
                "way": "object",
                "step": "delete",
                "collection": "approval_accounts",
                "filter": {"owner": "bob"},
                "update": {"$set": {"summary": "x"}},
            },
            "update",
            "delete",
            "filter",
        ),
        (
            {
                "way": "query",
                "step": "delete",
                "collection": "approval_accounts",
                "filter": {"owner": "bob"},
                "set": {"summary": "x"},
            },
            "set",
            "delete",
            "filter",
        ),
        # step=insert rejects filter, update, set, many, expected_count, hard
        (
            {
                "way": "object",
                "step": "insert",
                "collection": "approval_accounts",
                "documents": [{"owner": "carl"}],
                "filter": {"owner": "ann"},
            },
            "filter",
            "insert",
            "documents",
        ),
        (
            {
                "way": "object",
                "step": "insert",
                "collection": "approval_accounts",
                "documents": [{"owner": "carl"}],
                "update": {"$set": {"summary": "x"}},
            },
            "update",
            "insert",
            "documents",
        ),
        (
            {
                "way": "object",
                "step": "insert",
                "collection": "approval_accounts",
                "documents": [{"owner": "carl"}],
                "set": {"summary": "x"},
            },
            "set",
            "insert",
            "documents",
        ),
        (
            {
                "way": "object",
                "step": "insert",
                "collection": "approval_accounts",
                "documents": [{"owner": "carl"}],
                "many": True,
            },
            "many",
            "insert",
            "documents",
        ),
        (
            {
                "way": "object",
                "step": "insert",
                "collection": "approval_accounts",
                "documents": [{"owner": "carl"}],
                "expected_count": 1,
            },
            "expected_count",
            "insert",
            "documents",
        ),
        (
            {
                "way": "object",
                "step": "insert",
                "collection": "approval_accounts",
                "documents": [{"owner": "carl"}],
                "hard": True,
            },
            "hard",
            "insert",
            "documents",
        ),
        # step=restore rejects update, set, documents, hard
        (
            {
                "way": "query",
                "step": "restore",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "update": {"$set": {"summary": "x"}},
            },
            "update",
            "restore",
            "filter",
        ),
        (
            {
                "way": "object",
                "step": "restore",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "set": {"summary": "x"},
            },
            "set",
            "restore",
            "filter",
        ),
        (
            {
                "way": "query",
                "step": "restore",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "documents": [{}],
            },
            "documents",
            "restore",
            "filter",
        ),
        (
            {
                "way": "object",
                "step": "restore",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "hard": True,
            },
            "hard",
            "restore",
            "filter",
        ),
        # unknown extra argument
        (
            {
                "way": "query",
                "step": "update",
                "collection": "approval_accounts",
                "filter": {"owner": "ann"},
                "update": {"$set": {"summary": "hello"}},
                "sneaky_extra": True,
            },
            "sneaky_extra",
            "no argument",
            "Arguments:",
        ),
    ]

    for arguments, bad_name, err_sub, hint_sub in bad_calls:
        result = await toolbox.call("change", arguments)
        assert result["ok"] is False, (bad_name, result)
        assert bad_name in result["error"], (bad_name, result)
        assert err_sub in result["error"].lower(), (bad_name, err_sub, result)
        assert isinstance(result.get("hint"), str), (bad_name, result)
        assert hint_sub in result["hint"], (bad_name, hint_sub, result)

    # Also verify $unset on step="change" preserves DataService.REMOVAL_HINT.
    unset_result = await toolbox.call(
        "change",
        {
            "way": "object",
            "step": "change",
            "collection": "approval_accounts",
            "filter": {"owner": "ann"},
            "update": {"$unset": {"summary": ""}},
            "set": {"role": "member"},
        },
    )
    assert unset_result["ok"] is False
    assert "summary" in unset_result["error"]
    assert unset_result.get("hint") == DataService.REMOVAL_HINT

    # None of the refused calls mutated MongoDB.
    row = await accounts_db["approval_accounts"].find_one({"owner": "ann"})
    assert row is not None
    assert row["role"] == "member"
    assert row["summary"] == "helo"
    assert (
        await accounts_db["approval_accounts"].count_documents(
            {"owner": "bob"}
        )
        == 2
    )


# --------------------------------------------------------------- S2-302 (LOW)


async def test_diff_truncation_shows_remaining_count_for_update_insert_and_delete(
    make_client: Callable[..., Any],
    accounts_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    # 1. Update with 14 $set fields (> DIFF_ROWS=12) must say "and 2 more".
    script(
        call(
            "change",
            way="query",
            step="update",
            collection="approval_accounts",
            filter={"owner": "ann"},
            update={"$set": dict(FOURTEEN_FIELDS)},
        ),
        say("Done."),
    )
    client = await make_client(models=[ApprovalAccount])
    await _post(client, "/assistant/mode", mode="write")
    update_card = await _post(
        client, "/assistant/ask", text="update 14 fields"
    )
    assert update_card.status_code == 200
    assert "and 2 more" in unescape(update_card.text)
    await _post(client, "/assistant/decide", verdict="refuse")
    await _post(client, "/assistant/new")

    # 2. Insert with a document having 15 fields (> DIFF_ROWS=12) must say "and 3 more".
    insert_doc = {"owner": "carl", **FOURTEEN_FIELDS}
    script(
        call(
            "change",
            way="object",
            step="insert",
            collection="approval_accounts",
            documents=[insert_doc],
        ),
        say("Done."),
    )
    insert_card = await _post(
        client, "/assistant/ask", text="insert 15 fields"
    )
    assert insert_card.status_code == 200
    assert "and 3 more" in unescape(insert_card.text)
    await _post(client, "/assistant/decide", verdict="refuse")
    await _post(client, "/assistant/new")

    # 3. Delete matching dora's document (_id + owner + balance + 14 fields = 17 rows) -> "and 5 more".
    script(
        call(
            "change",
            way="query",
            step="delete",
            collection="approval_accounts",
            filter={"owner": "dora"},
        ),
        say("Done."),
    )
    delete_card = await _post(client, "/assistant/ask", text="delete dora")
    assert delete_card.status_code == 200
    assert "and 5 more" in unescape(delete_card.text)


async def test_card_title_uses_dry_run_count_and_ignores_decoy_or_mismatched_counts(
    make_client: Callable[..., Any],
    accounts_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    client = await make_client(models=[ApprovalAccount])
    await _post(client, "/assistant/mode", mode="write")

    # 1. Delete matching 2 docs with decoy `documents=[{}]`: title must NOT claim
    # "1 document" or show Documents=1; since dry_run refuses `documents`, title is generic
    # and the dry-run refusal is shown.
    script(
        call(
            "change",
            way="query",
            step="delete",
            collection="approval_accounts",
            filter={"owner": "bob"},
            many=True,
            documents=[{}],
        ),
        say("Done."),
    )
    decoy_delete_card = await _post(
        client, "/assistant/ask", text="delete bob"
    )
    assert decoy_delete_card.status_code == 200
    decoy_text = unescape(decoy_delete_card.text)
    assert "I need your approval to change 1 document" not in decoy_text
    assert "I need your approval to change documents" in decoy_text
    assert "Documents</dt><dd>1" not in decoy_delete_card.text
    assert "documents" in decoy_text.lower()
    await _post(client, "/assistant/decide", verdict="refuse")
    await _post(client, "/assistant/new")

    # 2. Delete matching 2 docs with a misleading model-supplied `expected_count=1`:
    # title MUST NOT trust model-given `expected_count=1` and claim "1 document".
    script(
        call(
            "change",
            way="query",
            step="delete",
            collection="approval_accounts",
            filter={"owner": "bob"},
            many=True,
            expected_count=1,
        ),
        say("Done."),
    )
    mismatched_card = await _post(
        client, "/assistant/ask", text="delete bob with wrong expected_count"
    )
    assert mismatched_card.status_code == 200
    mismatched_text = unescape(mismatched_card.text)
    assert "I need your approval to change 1 document" not in mismatched_text
    assert "I need your approval to change documents" in mismatched_text
    await _post(client, "/assistant/decide", verdict="refuse")
    await _post(client, "/assistant/new")

    # 3. Valid delete matching 2 docs (no expected_count) must use dry-run count in title.
    script(
        call(
            "change",
            way="query",
            step="delete",
            collection="approval_accounts",
            filter={"owner": "bob"},
            many=True,
        ),
        say("Done."),
    )
    valid_delete_card = await _post(
        client, "/assistant/ask", text="delete bob cleanly"
    )
    assert valid_delete_card.status_code == 200
    assert "I need your approval to change 2 documents" in unescape(
        valid_delete_card.text
    )
    await _post(client, "/assistant/decide", verdict="refuse")
    await _post(client, "/assistant/new")

    # 4. Insert of 2 documents uses len(documents) = 2 in the title.
    script(
        call(
            "change",
            way="object",
            step="insert",
            collection="approval_accounts",
            documents=[{"owner": "erin"}, {"owner": "frank"}],
        ),
        say("Done."),
    )
    insert_card = await _post(client, "/assistant/ask", text="insert two")
    assert insert_card.status_code == 200
    assert "I need your approval to change 2 documents" in unescape(
        insert_card.text
    )


# --------------------------------------------------------------- S2-304 (LOW)


async def test_waiting_approval_cannot_be_approved_after_write_right_is_revoked(
    make_embedded_client: Callable[..., Any],
    accounts_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    writer = Principal(
        name="pat",
        user_id="pat",
        roles=(
            AccessRole(
                name="editor",
                mode=Mode.FULL,
                collections=Collections.ALL,
                rights=frozenset(
                    {
                        Right.READ,
                        Right.QUERY,
                        Right.CREATE,
                        Right.EDIT,
                        Right.DELETE,
                        Right.ASSISTANT,
                    }
                ),
            ),
        ),
    )
    reader = Principal(
        name="pat",
        user_id="pat",
        roles=(
            AccessRole(
                name="viewer",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights=frozenset({Right.READ, Right.QUERY, Right.ASSISTANT}),
            ),
        ),
    )
    current: list[Principal] = [writer]

    script(
        call(
            "change",
            way="query",
            step="update",
            collection="approval_accounts",
            filter={"owner": "ann"},
            update={"$set": {"summary": "changed-by-pat"}},
        ),
        say("done"),
    )
    client = await make_embedded_client(
        models=[ApprovalAccount],
        config_options={"assistant": True},
        auth=lambda _request: current[0],
    )
    await client.post(
        "/assistant/mode", data={"mode": "write"}, headers=EMBEDDED_TOKEN
    )
    asked = await client.post(
        "/assistant/ask",
        data={"text": "change ann"},
        headers=EMBEDDED_TOKEN,
    )
    assert asked.status_code == 200
    assert "Approve and save" in asked.text

    # Lower pat to read-only while the approval card is still waiting.
    current[0] = reader
    panel = await client.get("/assistant/panel")
    assert panel.status_code == 200
    assert "Approve and save" not in panel.text
    assert "cannot be approved" in panel.text.lower()

    # Posting verdict=approve directly must return 400 with reason + hint,
    # NOT record "Approved the change.", and NOT consume the waiting approval.
    reader_csrf = csrf_from_html((await client.get("/")).text)
    decided = await client.post(
        "/assistant/decide",
        data={"verdict": "approve"},
        headers={"X-CSRF-Token": reader_csrf},
    )
    assert decided.status_code == 400
    assert "Approved the change." not in decided.text
    assert "cannot be approved" in decided.text.lower()
    assert "reject" in decided.text.lower() or "role" in decided.text.lower()
    row = await accounts_db["approval_accounts"].find_one({"owner": "ann"})
    assert row is not None
    assert row["summary"] == "helo"

    # Restoring pat's write role brings back the waiting card and allows approving it.
    current[0] = writer
    restored_panel = await client.get("/assistant/panel")
    assert restored_panel.status_code == 200
    assert "Approve and save" in restored_panel.text

    writer_csrf = csrf_from_html((await client.get("/")).text)
    approved = await client.post(
        "/assistant/decide",
        data={"verdict": "approve"},
        headers={"X-CSRF-Token": writer_csrf},
    )
    assert approved.status_code == 200
    assert "Approved the change." in approved.text
    row_after = await accounts_db["approval_accounts"].find_one(
        {"owner": "ann"}
    )
    assert row_after is not None
    assert row_after["summary"] == "changed-by-pat"


# --------------------------------------------------------------- S2-322 (LOW)


async def test_approval_enforces_dry_run_count_when_matching_documents_grow_or_shrink(
    make_client: Callable[..., Any],
    accounts_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    # Part 1: matching documents GROW from 2 -> 12 before approve.
    grow_model = script(
        call(
            "change",
            way="query",
            step="update",
            collection="approval_accounts",
            filter={"owner": "bob"},
            update={"$set": {"summary": "after"}},
            many=True,
        ),
        say("The count grew, nothing was updated."),
    )
    client = await make_client(models=[ApprovalAccount])
    await _post(client, "/assistant/mode", mode="write")
    asked = await _post(client, "/assistant/ask", text="update bob's accounts")
    assert asked.status_code == 200
    assert "A dry run says it matches 2 documents." in unescape(asked.text)

    await accounts_db["approval_accounts"].insert_many(
        [
            {
                "owner": "bob",
                "summary": "before",
                "role": "member",
                "balance": 0,
            }
            for _ in range(10)
        ]
    )

    decided = await _post(client, "/assistant/decide", verdict="approve")
    assert decided.status_code == 200
    assert (
        await accounts_db["approval_accounts"].count_documents(
            {"owner": "bob", "summary": "after"}
        )
        == 0
    )
    assert (
        await accounts_db["approval_accounts"].count_documents(
            {"owner": "bob", "summary": "before"}
        )
        == 12
    )
    grow_result = _last_tool_result(grow_model)
    assert grow_result["ok"] is False
    assert "expected 2 matching documents" in grow_result["error"]
    assert "matches 12" in grow_result["error"]
    assert "Check the filter" in str(grow_result.get("hint", ""))

    # Part 2: matching documents SHRINK from 12 -> 1 before approve.
    await _post(client, "/assistant/new")
    shrink_model = script(
        call(
            "change",
            way="query",
            step="update",
            collection="approval_accounts",
            filter={"owner": "bob"},
            update={"$set": {"summary": "after-shrink"}},
            many=True,
        ),
        say("The count shrank, nothing was updated."),
    )
    asked_shrink = await _post(
        client, "/assistant/ask", text="update bob's 12 accounts"
    )
    assert asked_shrink.status_code == 200
    assert "A dry run says it matches 12 documents." in unescape(
        asked_shrink.text
    )

    # Delete 11 of bob's 12 documents so only 1 remains.
    bobs = (
        await accounts_db["approval_accounts"]
        .find({"owner": "bob"})
        .to_list(length=12)
    )
    await accounts_db["approval_accounts"].delete_many(
        {"_id": {"$in": [doc["_id"] for doc in bobs[1:]]}}
    )

    decided_shrink = await _post(
        client, "/assistant/decide", verdict="approve"
    )
    assert decided_shrink.status_code == 200
    assert (
        await accounts_db["approval_accounts"].count_documents(
            {"owner": "bob", "summary": "after-shrink"}
        )
        == 0
    )
    assert (
        await accounts_db["approval_accounts"].count_documents(
            {"owner": "bob", "summary": "before"}
        )
        == 1
    )
    shrink_result = _last_tool_result(shrink_model)
    assert shrink_result["ok"] is False
    assert "expected 12 matching documents" in shrink_result["error"]
    assert "matches 1" in shrink_result["error"]
    assert "Check the filter" in str(shrink_result.get("hint", ""))


# --------------------------------------------------------------- S2-316 (LOW)


async def test_cancelled_or_killed_approve_after_mutation_never_executes_inc_twice(
    make_embedded_client: Callable[..., Any],
    accounts_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    post_tool_reached = asyncio.Event()
    release_hang = asyncio.Event()
    request_count = 0

    async def serve(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        nonlocal request_count
        try:
            req = await _read_request(reader)
            payload = json.loads(req.body.decode("utf-8"))
            model_name = payload.get("model", "gpt-4o-mini")
            request_count += 1
            if request_count == 1:
                body_obj = completion_tools(
                    model_name,
                    [
                        (
                            "change",
                            {
                                "way": "query",
                                "step": "update",
                                "collection": "approval_accounts",
                                "filter": {"owner": "ann"},
                                "update": {"$inc": {"balance": 1}},
                            },
                        )
                    ],
                    1,
                )
            elif request_count == 2:
                # Tool already ran $inc before this follow-up LLM call!
                post_tool_reached.set()
                await release_hang.wait()
                return
            else:
                body_obj = completion_text(model_name, "Finished.")
            body = json.dumps(body_obj).encode()
            head = (
                f"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                f"content-length: {len(body)}\r\nconnection: close\r\n\r\n"
            )
            writer.write(head.encode() + body)
            await writer.drain()
        except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(serve, LOCALHOST, FREE_PORT)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("OLLAMA_BASE_URL", f"http://{LOCALHOST}:{port}/v1")
    try:
        client = await make_embedded_client(
            models=[ApprovalAccount],
            config_options={"assistant": True},
        )
        await client.post(
            "/assistant/mode", data={"mode": "write"}, headers=EMBEDDED_TOKEN
        )
        asked = await client.post(
            "/assistant/ask",
            data={"text": "increment ann's balance"},
            headers=EMBEDDED_TOKEN,
        )
        assert asked.status_code == 200
        call_id = _call_id_from_card(asked.text)

        # Approve, wait until the tool has executed $inc and the follow-up LLM call hangs.
        approve_task = asyncio.create_task(
            client.post(
                "/assistant/decide",
                data={"verdict": "approve", "call": call_id},
                headers=EMBEDDED_TOKEN,
            )
        )
        await asyncio.wait_for(post_tool_reached.wait(), timeout=10.0)

        row_after_first = await accounts_db["approval_accounts"].find_one(
            {"owner": "ann"}
        )
        assert row_after_first is not None
        assert row_after_first["balance"] == 1

        # BEFORE cancelling (simulating SIGKILL / hard pod death where `finally` never runs):
        # the persisted chat row in MongoDB MUST ALREADY have cleared the pending approval!
        chat_row = await accounts_db["_beanie_admin_chats"].find_one({})
        assert chat_row is not None
        assert chat_row.get("approvals") == []

        approve_task.cancel()
        with suppress(asyncio.CancelledError):
            await approve_task
        release_hang.set()

        # Re-opening the panel must NOT offer the same approval card again and MUST tell
        # the person that the change was already made and logged.
        panel = await client.get("/assistant/panel")
        assert panel.status_code == 200
        assert "Approve and save" not in panel.text
        assert "The change was made and is in the edit log" in panel.text

        # Replaying POST /assistant/decide with the same call_id must return 400 with
        # the explicit error + hint and NEVER double-increment!
        replayed = await client.post(
            "/assistant/decide",
            data={"verdict": "approve", "call": call_id},
            headers=EMBEDDED_TOKEN,
        )
        assert replayed.status_code == 400
        assert "there is no change waiting" in replayed.text.lower()
        assert "Ask the assistant for a change first." in replayed.text

        row_after_replay = await accounts_db["approval_accounts"].find_one(
            {"owner": "ann"}
        )
        assert row_after_replay is not None
        assert row_after_replay["balance"] == 1
        assert (
            await accounts_db[
                journal_collection("_beanie_admin")
            ].count_documents(
                {
                    "via": "assistant",
                    "collection": "approval_accounts",
                    "status": "done",
                }
            )
            == 1
        )
    finally:
        release_hang.set()
        server.close()
        await server.wait_closed()


async def test_multi_approval_batch_cancelling_after_execution_never_replays_either(
    make_embedded_client: Callable[..., Any],
    accounts_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    post_tool_reached = asyncio.Event()
    release_hang = asyncio.Event()
    request_count = 0

    async def serve(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        nonlocal request_count
        try:
            req = await _read_request(reader)
            payload = json.loads(req.body.decode("utf-8"))
            model_name = payload.get("model", "gpt-4o-mini")
            request_count += 1
            if request_count == 1:
                body_obj = completion_tools(
                    model_name,
                    [
                        (
                            "change",
                            {
                                "way": "query",
                                "step": "update",
                                "collection": "approval_accounts",
                                "filter": {"owner": "ann"},
                                "update": {"$inc": {"balance": 1}},
                            },
                        ),
                        (
                            "change",
                            {
                                "way": "query",
                                "step": "update",
                                "collection": "approval_accounts",
                                "filter": {"owner": "dora"},
                                "update": {"$inc": {"balance": 1}},
                            },
                        ),
                    ],
                    1,
                )
            elif request_count == 2:
                post_tool_reached.set()
                await release_hang.wait()
                return
            else:
                body_obj = completion_text(model_name, "Both done.")
            body = json.dumps(body_obj).encode()
            head = (
                f"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                f"content-length: {len(body)}\r\nconnection: close\r\n\r\n"
            )
            writer.write(head.encode() + body)
            await writer.drain()
        except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(serve, LOCALHOST, FREE_PORT)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("OLLAMA_BASE_URL", f"http://{LOCALHOST}:{port}/v1")
    try:
        client = await make_embedded_client(
            models=[ApprovalAccount],
            config_options={"assistant": True},
        )
        await client.post(
            "/assistant/mode", data={"mode": "write"}, headers=EMBEDDED_TOKEN
        )
        asked = await client.post(
            "/assistant/ask",
            data={"text": "increment ann and dora"},
            headers=EMBEDDED_TOKEN,
        )
        assert asked.status_code == 200
        assert "Change 1 of 2" in asked.text
        call_id_1 = _call_id_from_card(asked.text)

        step_one = await client.post(
            "/assistant/decide",
            data={"verdict": "approve", "call": call_id_1},
            headers=EMBEDDED_TOKEN,
        )
        assert step_one.status_code == 200
        assert "Change 2 of 2" in step_one.text
        call_id_2 = _call_id_from_card(step_one.text)

        approve_task = asyncio.create_task(
            client.post(
                "/assistant/decide",
                data={"verdict": "approve", "call": call_id_2},
                headers=EMBEDDED_TOKEN,
            )
        )
        await asyncio.wait_for(post_tool_reached.wait(), timeout=10.0)

        ann = await accounts_db["approval_accounts"].find_one({"owner": "ann"})
        dora = await accounts_db["approval_accounts"].find_one(
            {"owner": "dora"}
        )
        assert ann is not None
        assert ann["balance"] == 1
        assert dora is not None
        assert dora["balance"] == 1

        # Persisted chat row in MongoDB MUST ALREADY have cleared approvals before cancel.
        chat_row = await accounts_db["_beanie_admin_chats"].find_one({})
        assert chat_row is not None
        assert chat_row.get("approvals") == []

        approve_task.cancel()
        with suppress(asyncio.CancelledError):
            await approve_task
        release_hang.set()

        panel = await client.get("/assistant/panel")
        assert panel.status_code == 200
        assert "Approve and save" not in panel.text
        assert "The change was made and is in the edit log" in panel.text

        for stale_id in (call_id_1, call_id_2):
            replayed = await client.post(
                "/assistant/decide",
                data={"verdict": "approve", "call": stale_id},
                headers=EMBEDDED_TOKEN,
            )
            assert replayed.status_code == 400
            assert "there is no change waiting" in replayed.text.lower()

        ann_after = await accounts_db["approval_accounts"].find_one(
            {"owner": "ann"}
        )
        dora_after = await accounts_db["approval_accounts"].find_one(
            {"owner": "dora"}
        )
        assert ann_after is not None
        assert ann_after["balance"] == 1
        assert dora_after is not None
        assert dora_after["balance"] == 1
    finally:
        release_hang.set()
        server.close()
        await server.wait_closed()


async def test_unknown_step_arguments_and_run_timeout_and_pre_mutation_cancel(
    accounts_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    from beanie.platform.admin._assistant import Assistant, Chat
    from beanie.platform.mcp._vocabulary import (
        CHANGE_ARGUMENTS,
        step_arguments,
    )

    # Unknown step falls back to all CHANGE_ARGUMENTS so nothing is hidden.
    assert step_arguments("unknown-step") == CHANGE_ARGUMENTS

    # A hung provider hits run_timeout (< LEASE) and reports a clear timeout message,
    # and cancelling before any mutation leaves the chat without a reset notice.
    started = asyncio.Event()
    release = asyncio.Event()

    async def hang_serve(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await _read_request(reader)
            started.set()
            await release.wait()
        except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(hang_serve, LOCALHOST, FREE_PORT)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("OLLAMA_BASE_URL", f"http://{LOCALHOST}:{port}/v1")
    try:
        service = DataService(
            accounts_db,
            policy=Policy(mode=Mode.FULL),
            models={"approval_accounts": ApprovalAccount},
            journal=Journal(accounts_db),
        )
        toolbox = Toolbox(service)

        # 1. TimeoutError branch.
        assistant_timeout = Assistant(run_timeout=0.05)
        chat_timeout = Chat(provider="ollama", model="some-model", mode="read")
        await assistant_timeout.ask(
            chat_timeout,
            "hello",
            toolbox=toolbox,
            visible={},
            key=None,
        )
        assert any("too long" in turn.text for turn in chat_timeout.turns), (
            chat_timeout.turns
        )

        # 2. Cancelled before any mutation: BaseException re-raises without reset notice.
        started.clear()
        assistant_cancel = Assistant(run_timeout=5.0)
        chat_cancel = Chat(provider="ollama", model="some-model", mode="read")
        task = asyncio.create_task(
            assistant_cancel.ask(
                chat_cancel,
                "hello",
                toolbox=toolbox,
                visible={},
                key=None,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=5.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not any(
            "The change was made" in turn.text for turn in chat_cancel.turns
        )
        # 3. Timeout AFTER an approved mutation runs: mark_reset() fires in failed().
        post_inc = asyncio.Event()
        inc_req = 0

        async def inc_then_hang(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            nonlocal inc_req
            try:
                req = await _read_request(reader)
                payload = json.loads(req.body.decode("utf-8"))
                model_name = payload.get("model", "gpt-4o-mini")
                inc_req += 1
                if inc_req == 1:
                    body_obj = completion_tools(
                        model_name,
                        [
                            (
                                "change",
                                {
                                    "way": "query",
                                    "step": "update",
                                    "collection": "approval_accounts",
                                    "filter": {"owner": "ann"},
                                    "update": {"$inc": {"balance": 1}},
                                },
                            )
                        ],
                        1,
                    )
                    body = json.dumps(body_obj).encode()
                    head = (
                        "HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                        f"content-length: {len(body)}\r\nconnection: close\r\n\r\n"
                    )
                    writer.write(head.encode() + body)
                    await writer.drain()
                else:
                    post_inc.set()
                    await release.wait()
            except (
                asyncio.CancelledError,
                ConnectionResetError,
                BrokenPipeError,
            ):
                pass
            finally:
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()

        inc_server = await asyncio.start_server(
            inc_then_hang, LOCALHOST, FREE_PORT
        )
        inc_port = inc_server.sockets[0].getsockname()[1]
        monkeypatch.setenv(
            "OLLAMA_BASE_URL", f"http://{LOCALHOST}:{inc_port}/v1"
        )
        try:
            assistant_after = Assistant(run_timeout=0.15)
            chat_after = Chat(
                provider="ollama", model="some-model", mode="write"
            )
            await assistant_after.ask(
                chat_after,
                "increment ann",
                toolbox=toolbox,
                visible={},
                key=None,
            )
            assert chat_after.pending is not None
            await assistant_after.decide(
                chat_after,
                True,
                toolbox=toolbox,
                visible={},
                key=None,
            )
            assert post_inc.is_set()
            assert chat_after.approvals == []
            assert any("too long" in turn.text for turn in chat_after.turns), (
                chat_after.turns
            )
            assert any(
                "The change was made and is in the edit log" in turn.text
                for turn in chat_after.turns
            ), chat_after.turns
            ann_row = await accounts_db["approval_accounts"].find_one(
                {"owner": "ann"}
            )
            assert ann_row is not None
            assert ann_row["balance"] == 1
        finally:
            release.set()
            inc_server.close()
            await inc_server.wait_closed()
    finally:
        release.set()
        server.close()
        await server.wait_closed()


async def test_approved_saved_query_delete_persists_before_execution(
    make_embedded_client: Callable[..., Any],
    accounts_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    # 1. Create a brand-new saved query (non-approved path in saved_tool).
    script(
        call(
            "saved",
            action="save",
            name="ann_accounts",
            collection="approval_accounts",
            pipeline=[{"$match": {"owner": "ann"}}],
        ),
        say("Saved ann_accounts."),
    )
    client = await make_embedded_client(
        models=[ApprovalAccount],
        config_options={"assistant": True},
    )
    await client.post(
        "/assistant/mode", data={"mode": "write"}, headers=EMBEDDED_TOKEN
    )
    created = await client.post(
        "/assistant/ask",
        data={"text": "save a query for ann"},
        headers=EMBEDDED_TOKEN,
    )
    assert created.status_code == 200
    assert "Saved ann_accounts." in created.text

    # 1b. Overwriting in Auto mode runs without approval (covers non-approved branch in saved_tool).
    await client.post(
        "/assistant/mode", data={"mode": "auto"}, headers=EMBEDDED_TOKEN
    )
    script(
        call(
            "saved",
            action="save",
            name="ann_accounts",
            collection="approval_accounts",
            pipeline=[{"$match": {"owner": "ann"}}],
        ),
        say("Overwrote ann_accounts."),
    )
    overwrote = await client.post(
        "/assistant/ask",
        data={"text": "update ann_accounts"},
        headers=EMBEDDED_TOKEN,
    )
    assert overwrote.status_code == 200
    assert "Overwrote ann_accounts." in overwrote.text

    # 2. Delete the saved query -> requires approval -> approving commits before execution.
    await client.post(
        "/assistant/mode", data={"mode": "write"}, headers=EMBEDDED_TOKEN
    )
    script(
        call("saved", action="delete", name="ann_accounts"),
        say("Deleted ann_accounts."),
    )
    asked = await client.post(
        "/assistant/ask",
        data={"text": "delete ann_accounts"},
        headers=EMBEDDED_TOKEN,
    )
    assert asked.status_code == 200
    assert "Approve and save" in asked.text
    call_id = _call_id_from_card(asked.text)

    decided = await client.post(
        "/assistant/decide",
        data={"verdict": "approve", "call": call_id},
        headers=EMBEDDED_TOKEN,
    )
    assert decided.status_code == 200
    assert "Deleted ann_accounts." in decided.text
    chat_row = await accounts_db["_beanie_admin_chats"].find_one({})
    assert chat_row is not None
    assert chat_row.get("approvals") == []


# ------------------------------------------- S3-004 / S3-021 / S3-V01 (HIGH)


class SoftLedgerEntry(Document):
    label: str
    status: str = "open"

    class Settings:
        name = "auto_soft_ledger"
        use_soft_delete = True


class ArchivedLedgerEntry(Document):
    label: str
    status: str = "open"

    class Settings:
        name = "auto_archived_ledger"
        use_soft_delete = True
        deleted_key = "archived_at"


class AutoSpecies(Document):
    name: str

    class Settings:
        name = "auto_species"
        is_root = True


class AutoWolf(AutoSpecies):
    pack: str = "north"


def _assert_class_key_refusal_answer(result: dict[str, Any], key: str) -> None:
    assert result["ok"] is False, result
    message = str(result.get("error", ""))
    lowered = message.lower()
    assert key in message, f"expected {key!r} in error: {message!r}"
    assert "class key" in lowered, (
        f"expected explicit class-key refusal message, got: {message!r}"
    )
    assert "cannot be changed" in lowered, (
        f"expected explicit class-key refusal message, got: {message!r}"
    )
    hint = str(result.get("hint") or "")
    hint_lower = hint.lower()
    assert hint, f"expected non-empty hint for class-key refusal: {result!r}"
    assert key in hint, f"expected hint naming {key!r}, got: {hint!r}"
    assert "leave" in hint_lower or "remove" in hint_lower, (
        f"expected actionable hint naming {key!r}, got: {hint!r}"
    )


async def test_auto_mode_requires_approval_for_updates_touching_soft_delete_key(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    from beanie.platform.admin._assistant import is_critical

    await init_on(scratch_db, SoftLedgerEntry, ArchivedLedgerEntry)
    await SoftLedgerEntry(label="keep-me", status="open").insert()
    await ArchivedLedgerEntry(label="custom-keep", status="open").insert()

    service = DataService(
        scratch_db,
        Policy(mode=Mode.FULL),
        models={
            "auto_soft_ledger": SoftLedgerEntry,
            "auto_archived_ledger": ArchivedLedgerEntry,
        },
        journal=Journal(scratch_db),
    )
    box = Toolbox(
        service,
        models={
            "SoftLedgerEntry": SoftLedgerEntry,
            "ArchivedLedgerEntry": ArchivedLedgerEntry,
        },
    )

    for collection, key in (
        ("auto_soft_ledger", "_deleted_at"),
        ("auto_archived_ledger", "archived_at"),
    ):
        label = (
            "keep-me" if collection == "auto_soft_ledger" else "custom-keep"
        )
        for update in (
            {"$set": {key: {"$date": "2026-12-20T00:00:00Z"}}},
            {"$unset": {key: ""}},
            {"$rename": {"label": key}},
            {"$rename": {key: "moved_mark"}},
            {"$setOnInsert": {key: {"$date": "2026-12-20T00:00:00Z"}}},
            {"$set": {f"{key}.sub": "nested"}},
        ):
            assert (
                await is_critical(
                    box,
                    {
                        "way": "query",
                        "step": "update",
                        "collection": collection,
                        "filter": {"label": label},
                        "update": update,
                    },
                )
                is True
            ), f"expected is_critical=True for {collection} {update!r}"

        # Object way (`step="change"`) touching the soft-delete key via `set`
        assert (
            await is_critical(
                box,
                {
                    "way": "object",
                    "step": "change",
                    "collection": collection,
                    "filter": {"label": label},
                    "set": {key: {"$date": "2026-12-20T00:00:00Z"}},
                },
            )
            is True
        ), f"expected is_critical=True for object change setting {key!r}"

        # Negative control: ordinary update/change on the same soft-delete model is NOT critical.
        assert (
            await is_critical(
                box,
                {
                    "way": "query",
                    "step": "update",
                    "collection": collection,
                    "filter": {"label": label},
                    "update": {"$set": {"status": "closed"}},
                },
            )
            is False
        ), f"expected is_critical=False for normal update on {collection}"
        assert (
            await is_critical(
                box,
                {
                    "way": "object",
                    "step": "change",
                    "collection": collection,
                    "filter": {"label": label},
                    "set": {"status": "closed"},
                },
            )
            is False
        ), (
            f"expected is_critical=False for normal object change on {collection}"
        )

    # Missing collection falls through to the dry run (which refuses it as critical).
    assert (
        await is_critical(
            box,
            {
                "way": "query",
                "step": "update",
                "filter": {"label": "keep-me"},
                "update": {"$set": {"status": "closed"}},
            },
        )
        is True
    )

    # Through the real HTTP assistant in Auto mode, setting default _deleted_at
    # MUST pause with an approval card and MUST NOT auto-execute.
    script(
        call(
            "change",
            way="query",
            step="update",
            collection="auto_soft_ledger",
            filter={"label": "keep-me"},
            update={
                "$set": {"_deleted_at": {"$date": "2026-12-20T00:00:00Z"}}
            },
        ),
        say("Waiting for approval."),
    )
    client = await make_client(models=[SoftLedgerEntry, ArchivedLedgerEntry])
    await _post(client, "/assistant/mode", mode="auto")
    asked = await _post(client, "/assistant/ask", text="archive keep-me")
    assert asked.status_code == 200
    assert "Approve and save" in asked.text

    row = await scratch_db["auto_soft_ledger"].find_one({"label": "keep-me"})
    assert row is not None
    assert row.get("_deleted_at") is None
    assert await SoftLedgerEntry.find({"label": "keep-me"}).count() == 1

    # Clear pending approval before asking about the custom deleted_key collection.
    denied = await _post(
        client,
        "/assistant/decide",
        verdict="deny",
        call=_call_id_from_card(asked.text),
    )
    assert denied.status_code == 200

    # Same HTTP Auto-mode check for custom deleted_key (`archived_at`).
    script(
        call(
            "change",
            way="query",
            step="update",
            collection="auto_archived_ledger",
            filter={"label": "custom-keep"},
            update={
                "$set": {"archived_at": {"$date": "2026-12-20T00:00:00Z"}}
            },
        ),
        say("Waiting for approval."),
    )
    asked_custom = await _post(
        client, "/assistant/ask", text="archive custom-keep"
    )
    assert asked_custom.status_code == 200
    assert "Approve and save" in asked_custom.text

    custom_row = await scratch_db["auto_archived_ledger"].find_one(
        {"label": "custom-keep"}
    )
    assert custom_row is not None
    assert custom_row.get("archived_at") is None
    assert (
        await ArchivedLedgerEntry.find({"label": "custom-keep"}).count() == 1
    )


async def test_auto_mode_requires_approval_for_unsetting_soft_delete_key(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    await init_on(scratch_db, SoftLedgerEntry)
    entry = await SoftLedgerEntry(label="restore-me", status="open").insert()
    await entry.delete()
    deleted_row = await scratch_db["auto_soft_ledger"].find_one(
        {"label": "restore-me"}
    )
    assert deleted_row is not None
    original_deleted_at = deleted_row.get("_deleted_at")
    assert original_deleted_at is not None

    script(
        call(
            "change",
            way="query",
            step="update",
            collection="auto_soft_ledger",
            filter={"label": "restore-me"},
            update={"$unset": {"_deleted_at": ""}},
        ),
        say("Waiting for approval."),
    )
    client = await make_client(models=[SoftLedgerEntry])
    await _post(client, "/assistant/mode", mode="auto")
    asked = await _post(client, "/assistant/ask", text="unset delete mark")
    assert asked.status_code == 200
    assert "Approve and save" in asked.text

    row_after = await scratch_db["auto_soft_ledger"].find_one(
        {"label": "restore-me"}
    )
    assert row_after is not None
    assert row_after.get("_deleted_at") == original_deleted_at


async def test_auto_mode_refuses_class_key_mutation_and_preserves_document(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    await init_on(scratch_db, AutoSpecies, AutoWolf)
    await AutoWolf(name="fang", pack="north").insert()

    model = script(
        call(
            "change",
            way="query",
            step="update",
            collection="auto_species",
            filter={"name": "fang"},
            update={"$set": {"_class_id": "Nothing.AtAll"}},
        ),
        say("The class key cannot be changed."),
    )
    client = await make_client(models=[AutoSpecies, AutoWolf])
    await _post(client, "/assistant/mode", mode="auto")
    asked = await _post(client, "/assistant/ask", text="retype fang")
    assert asked.status_code == 200

    # Even in Auto mode, the document MUST NOT be silently mutated or hidden.
    row = await scratch_db["auto_species"].find_one({"name": "fang"})
    assert row is not None
    assert row["_class_id"] == "AutoSpecies.AutoWolf"
    visible = await AutoSpecies.find(
        {"name": "fang"}, with_children=True
    ).to_list()
    assert len(visible) == 1

    # Either Auto paused behind an approval card (which still refuses on approve)
    # or the tool returned the refusal directly: in BOTH cases assert explicit
    # refusal error + actionable hint, and verify MongoDB stays unchanged.
    if "Approve and save" in asked.text:
        call_id = _call_id_from_card(asked.text)
        decided = await _post(
            client, "/assistant/decide", verdict="approve", call=call_id
        )
        assert decided.status_code == 200
        tool_result = _last_tool_result(model)
    else:
        tool_result = _last_tool_result(model)

    _assert_class_key_refusal_answer(tool_result, "_class_id")
    row_after = await scratch_db["auto_species"].find_one({"name": "fang"})
    assert row_after is not None
    assert row_after["_class_id"] == "AutoSpecies.AutoWolf"


async def test_auto_mode_executes_ordinary_updates_on_soft_delete_and_inheritance_models(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    await init_on(scratch_db, SoftLedgerEntry, AutoSpecies, AutoWolf)
    await SoftLedgerEntry(label="normal-entry", status="open").insert()
    await AutoWolf(name="luna", pack="north").insert()

    client = await make_client(models=[SoftLedgerEntry, AutoSpecies, AutoWolf])
    await _post(client, "/assistant/mode", mode="auto")

    script(
        call(
            "change",
            way="query",
            step="update",
            collection="auto_soft_ledger",
            filter={"label": "normal-entry"},
            update={"$set": {"status": "closed"}},
        ),
        say("Updated normal-entry."),
    )
    soft_resp = await _post(
        client, "/assistant/ask", text="close normal-entry"
    )
    assert soft_resp.status_code == 200
    assert "Approve and save" not in soft_resp.text
    soft_row = await scratch_db["auto_soft_ledger"].find_one(
        {"label": "normal-entry"}
    )
    assert soft_row is not None
    assert soft_row["status"] == "closed"

    script(
        call(
            "change",
            way="query",
            step="update",
            collection="auto_species",
            filter={"name": "luna"},
            update={"$set": {"pack": "south"}},
        ),
        say("Updated luna."),
    )
    wolf_resp = await _post(
        client, "/assistant/ask", text="move luna to south pack"
    )
    assert wolf_resp.status_code == 200
    assert "Approve and save" not in wolf_resp.text
    wolf_row = await scratch_db["auto_species"].find_one({"name": "luna"})
    assert wolf_row is not None
    assert wolf_row["pack"] == "south"
    assert wolf_row["_class_id"] == "AutoSpecies.AutoWolf"
