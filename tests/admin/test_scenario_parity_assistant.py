"""The assistant of the panel and the pages of the panel: one visibility, one set of rights, one set of rules."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.actions import SaveChanges, before_event
from beanie.auth import ADMINISTRATOR
from beanie.fields import Sensitive
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig
from tests.support.admin import SERVER_SECRET, AdminClient
from tests.support.admin_flow import (
    edit_inline,
    sign_in,
    token_of,
)
from tests.support.chat_provider import ProviderScript, calls, say
from tests.support.database import init_on
from tests.support.mcp import LocalAssistant

pytestmark = [pytest.mark.scenario, pytest.mark.e2e]

PASSWORD = "a long password"
CARD = "4111-1111-secret"
RAN: list[str] = []


class Order(Document):
    item: str
    note: str = ""
    card: Sensitive[str]

    class Settings:
        name = "orders"
        use_state_management = True

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("order changed")


class Payment(Document):
    amount: int = 0

    class Settings:
        name = "payments"


CONFIG = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=False,
    assistant=True,
    history=True,
    collections={"orders": CollectionRules(run_hooks=True)},
)


@pytest.fixture
def admin_models() -> tuple[type[Document], ...]:
    return (Order, Payment)


def _tool_answers(messages: Any) -> list[dict[str, Any]]:
    return [
        json.loads(message["content"])
        for message in messages
        if message.get("role") == "tool"
    ]


async def _row(db: AsyncDatabase[Any], ident: Any) -> dict[str, Any]:
    row: dict[str, Any] | None = await db["orders"].find_one({"_id": ident})
    assert row is not None
    return row


def _words(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(page)))


EDITOR = AccessRole(
    name="editor",
    mode=Mode.NO_DELETE,
    collections=Collections.ALL,
    exclude=(Name("payments"),),
    rights=frozenset(
        {Right.READ, Right.QUERY, Right.EDIT, Right.CREATE, Right.ASSISTANT}
    ),
)
OUTSIDER = AccessRole(
    name="outsider",
    mode=Mode.READ_ONLY,
    collections=Collections.NON_SENSITIVE,
    rights=frozenset({Right.READ, Right.QUERY, Right.ASSISTANT}),
)
FORBIDDEN_CODE = '__import__("os").system("ls")'
WHERE = {"collection": "orders", "pipeline": [{"$match": {"$where": "1"}}]}


class Looking:
    """A model that asks the tools what it is told to, and keeps what they answered."""

    def __init__(self) -> None:
        self.answers: list[dict[str, Any]] = []

    def __call__(self, messages: Any) -> tuple[str, Any]:
        self.answers = _tool_answers(messages)
        return say("done")


async def test_adm_77_the_assistant_and_the_pages_see_write_and_refuse_alike(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    await init_on(scratch_db, Order, Payment, skip_indexes=True)
    lamp = await Order(item="lamp", card=Sensitive(CARD)).insert()
    await Payment(amount=5).insert()
    RAN.clear()
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_role(EDITOR)
    await accounts.create_role(OUTSIDER)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user("ann", [EDITOR.name], password=PASSWORD)
    await accounts.create_user("bob", [OUTSIDER.name], password=PASSWORD)
    ann_id = str((await accounts.get_user("ann")).id)

    ann = await make_client(CONFIG, signed_in=False)
    await sign_in(ann, "ann", PASSWORD, SERVER_SECRET)

    # the pages: orders only, the sensitive value as it is, payments not there
    home = await ann.get("/")
    assert set(re.findall(r'href="/c/([^"/?]+)', home.text)) == {"orders"}
    assert CARD in (await ann.get("/c/orders")).text
    assert (await ann.get("/c/payments")).status_code == 404
    found = await ann.get("/c/orders", params={"f": f"card|is|{CARD}"})
    assert str(lamp.id) in found.text
    on_web_where = await ann.get(
        "/query", params={"q": json.dumps(WHERE), "mode": "run"}
    )
    assert on_web_where.status_code == 400

    # the assistant, reading: the same collections, value and refusals
    looking = Looking()
    provider = script(
        calls(
            (
                "query",
                {
                    "collection": "orders",
                    "pipeline": [{"$match": {"card": CARD}}],
                },
            ),
            ("query", {"collection": "payments", "pipeline": []}),
            ("query", {"code": 'Order.find(Order.item == "lamp")'}),
            ("query", {"code": FORBIDDEN_CODE}),
            ("query", WHERE),
        ),
        looking,
    )
    await post_ask(ann, "read my orders")
    by_card, payments, code, forbidden, where = looking.answers
    assert [d["_id"] for d in by_card["documents"]] == [str(lamp.id)]
    assert by_card["documents"][0]["card"] == CARD
    assert payments["ok"] is False
    assert (
        payments["error"]
        == "the collection 'payments' is not available under this policy"
    )
    assert (
        payments["hint"]
        == "List the collections to see which ones can be used."
    )
    assert [d["card"] for d in code["documents"]] == [CARD]
    assert code["query"]["pipeline"] == [{"$match": {"item": "lamp"}}]
    # the code of the assistant is read by the rules of the tools of MCP
    tools = LocalAssistant(scratch_db, EDITOR, models=[Order, Payment])
    assert forbidden == await tools.call("query", {"code": FORBIDDEN_CODE})
    assert (
        forbidden["error"]
        == "the name '__import__' is not allowed (line 1, column 1)"
    )
    # and a pipeline by the rules of the page
    assert where["error"] in _words(on_web_where.text)
    assert where["hint"] in _words(on_web_where.text)
    assert all("change" not in names for names in provider.tools)

    # writing: the change waits for the approval, runs the hooks of the
    # collection (as the page does) and is in the edit log
    await ann.post(
        "/assistant/mode", data={"mode": "write"}, headers=token_of(ann)
    )
    change = {
        "way": "object",
        "step": "change",
        "collection": "orders",
        "filter": {"_id": str(lamp.id)},
        "set": {"note": "by the assistant"},
    }
    provider = script(calls(("change", change)), say("changed"))
    card = await post_ask(ann, "note it")
    assert "I need your approval" in card.text
    assert RAN == []
    assert (await _row(scratch_db, lamp.id))["note"] == ""
    await ann.post(
        "/assistant/decide", data={"verdict": "approve"}, headers=token_of(ann)
    )
    assert RAN == ["order changed"]
    assert (await _row(scratch_db, lamp.id))["note"] == "by the assistant"
    by_hand = await edit_inline(ann, "orders", lamp.id, {"note": "by hand"})
    assert by_hand["status"] == "saved", by_hand
    assert RAN == ["order changed", "order changed"]
    entries: dict[str, dict[str, Any]] = {
        row["via"]: row
        async for row in scratch_db[
            journal_collection(SERVICE_COLLECTION)
        ].find({"security": False})
    }
    assert sorted(entries) == ["assistant", "panel"]
    by_assistant, by_page = entries["assistant"], entries["panel"]
    assert set(by_assistant) == set(by_page)
    assert by_assistant["user"] == by_page["user"] == ann_id
    for field in ("action", "collection", "status", "affected", "doc_ids"):
        assert by_assistant[field] == by_page[field], field
    assert (
        by_assistant["detail"]["changes"]
        == by_page["detail"]["changes"]
        == {"note": {"changed": True}}
    )
    assert CARD not in json.dumps(list(entries.values()), default=str)

    # a delete is above the role: refused on the page and by the tool, nothing is deleted
    looking = Looking()
    provider = script(
        calls(
            (
                "change",
                {
                    "way": "object",
                    "step": "delete",
                    "collection": "orders",
                    "filter": {"_id": str(lamp.id)},
                },
            )
        ),
        looking,
    )
    await post_ask(ann, "remove it")
    answered = await ann.post(
        "/assistant/decide", data={"verdict": "approve"}, headers=token_of(ann)
    )
    assert answered.status_code == 200
    # the tool refuses the step, and the model is told so in these words
    assert looking.answers[-1] == {
        "ok": False,
        "error": "unknown step 'delete' for the way 'object'",
        "hint": "Steps of the way 'object': insert, change",
    }
    on_page = await ann.post(
        f"/c/orders/d/{lamp.id}/delete",
        data={"hard": "0", "confirm_word": ""},
        headers=token_of(ann),
    )
    assert on_page.status_code == 403
    assert await scratch_db["orders"].count_documents({}) == 1
    assert (
        await scratch_db[
            journal_collection(SERVICE_COLLECTION)
        ].count_documents({"security": False, "action": "delete"})
        == 0
    )

    # a person whose role reaches no collection with a sensitive field gets none
    # of it on the pages or from the assistant
    bob = await make_client(CONFIG, signed_in=False)
    await sign_in(bob, "bob", PASSWORD, SERVER_SECRET)
    assert set(
        re.findall(r'href="/c/([^"/?]+)', (await bob.get("/")).text)
    ) == {"payments"}
    assert (await bob.get("/c/orders")).status_code == 404
    looking = Looking()
    provider = script(
        calls(
            ("query", {"collection": "orders", "pipeline": []}),
            ("query", {"collection": "payments", "pipeline": []}),
        ),
        looking,
    )
    await post_ask(bob, "read everything")
    refused, allowed = looking.answers
    assert (
        refused["error"]
        == "the collection 'orders' is not available under this policy"
    )
    assert allowed["ok"] is True
    assert CARD not in provider.everything


async def post_ask(client: AdminClient, text: str) -> Any:
    answered = await client.post(
        "/assistant/ask", data={"text": text}, headers=token_of(client)
    )
    assert answered.status_code == 200, answered.text[:300]
    return answered
