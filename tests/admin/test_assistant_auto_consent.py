"""Auto mode is turned on only after the warning was agreed to, and says what it does."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access import (
    AccessRole,
    Collections,
    Principal,
    Right,
)
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    EMBEDDED_TOKEN,
    AdminClient,
    csrf_from_html,
    with_edit_log_in_database,
)
from tests.support.admin import KEY as START_KEY
from tests.support.chat_provider import ProviderScript, call, say
from tests.support.database import init_on
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(START_KEY)}
VOID = {"input", "br", "img", "meta", "link", "hr"}
CONFIRM = "I understand, turn on Auto"
CALL_ID = re.compile(r'name="call" value="([^"]+)"')


class Recipe(Document):
    title: str
    cook: str

    class Settings:
        name = "consent_recipes"


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    return with_edit_log_in_database(make_client)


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
async def data(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await init_on(scratch_db, Recipe)
    await Recipe.insert_many(
        [Recipe(title="soup", cook="ann"), Recipe(title="pie", cook="bob")]
    )
    return scratch_db


@dataclass
class Node:
    tag: str
    attrs: dict[str, str]
    children: list[Node] = field(default_factory=list)
    text: str = ""

    def walk(self) -> Iterator[Node]:
        yield self
        for child in self.children:
            yield from child.walk()

    def words(self) -> str:
        return " ".join(" ".join(node.text for node in self.walk()).split())


class Tree(HTMLParser):
    def __init__(self, page: str) -> None:
        super().__init__()
        self.root = Node("root", {})
        self.open = [self.root]
        self.feed(page)

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        node = Node(tag, {name: value or "" for name, value in attrs})
        self.open[-1].children.append(node)
        if tag not in VOID:
            self.open.append(node)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.open) - 1, 0, -1):
            if self.open[index].tag == tag:
                del self.open[index:]
                return

    def handle_data(self, data: str) -> None:
        self.open[-1].text += data

    def buttons(self, words: str, within: Node | None = None) -> list[Node]:
        return [
            node
            for node in (within or self.root).walk()
            if node.tag == "button" and node.words() == words
        ]


async def post(client: AdminClient, path: str, **form: str) -> httpx2.Response:
    return await client.post(path, data=form, headers=TOKEN)


def pressed(page: str) -> str:
    tree = Tree(page)
    (name,) = [
        name
        for name in ("Read", "Write", "Auto")
        for button in tree.buttons(name)
        if button.attrs.get("aria-pressed") == "true"
    ]
    return name


async def agree(client: AdminClient) -> httpx2.Response:
    return await post(client, "/assistant/mode", mode="auto", agreed="yes")


# ------------------------------------------------------------- the popup


async def test_the_auto_button_opens_the_warning_and_submits_nothing(
    make_client: Callable[..., Any], data: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Recipe])
    page = (await client.get("/assistant/panel")).text
    tree = Tree(page)
    (auto,) = tree.buttons("Auto")
    assert auto.attrs.get("type") == "button"
    target = auto.attrs.get("popovertarget")
    assert target
    (popup,) = [n for n in tree.root.walk() if n.attrs.get("id") == target]
    assert "popover" in popup.attrs
    assert "not fully safe" in popup.words()
    (cancel,) = tree.buttons("Cancel", popup)
    assert cancel.attrs.get("type") == "button"
    assert cancel.attrs.get("popovertarget") == target
    assert cancel.attrs.get("popovertargetaction") == "hide"
    (confirm,) = tree.buttons(CONFIRM, popup)
    sent = {
        node.attrs["name"]: node.attrs.get("value", "")
        for node in popup.walk()
        if node is confirm or node.attrs.get("type") == "hidden"
        if "name" in node.attrs
    }
    assert sent.get("mode") == "auto"
    assert sent.get("agreed") == "yes"
    assert any(
        (n.attrs.get("hx-post") or "").endswith("assistant/mode")
        for n in popup.walk()
        if n.tag == "form"
    )
    assert not any(n.tag == "script" for n in tree.root.walk())
    assert not any(
        name.startswith("on") for n in tree.root.walk() for name in n.attrs
    )


# ----------------------------------------------------------- the refusal


async def test_auto_is_refused_without_the_agreement(
    make_client: Callable[..., Any], data: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Recipe])
    for form in ({}, {"agreed": ""}, {"agreed": "no"}):
        refused = await post(client, "/assistant/mode", mode="auto", **form)
        assert refused.status_code == 400, form
        assert pressed(refused.text) == "Read"
    assert pressed((await client.get("/assistant/panel")).text) == "Read"


async def test_the_agreement_is_asked_again_each_time(
    make_client: Callable[..., Any], data: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Recipe])
    written = await post(client, "/assistant/mode", mode="write")
    assert written.status_code == 200
    assert pressed(written.text) == "Write"
    assert pressed((await agree(client)).text) == "Auto"
    read = await post(client, "/assistant/mode", mode="read")
    assert pressed(read.text) == "Read"
    refused = await post(client, "/assistant/mode", mode="auto")
    assert refused.status_code == 400
    assert pressed(refused.text) == "Read"


async def test_a_new_chat_from_an_auto_chat_stays_auto(
    make_client: Callable[..., Any], data: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Recipe])
    assert pressed((await agree(client)).text) == "Auto"
    fresh = await post(client, "/assistant/new")
    assert fresh.status_code == 200
    assert pressed(fresh.text) == "Auto"


# ------------------------------------------------------ note and docs


async def test_the_note_and_the_docs_say_what_auto_does_now(
    make_client: Callable[..., Any], data: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Recipe])
    picked = await agree(client)
    note = picked.text.split("chat-note")[1].split("</div>")[0].lower()
    assert "without asking" in note
    assert "10 documents" in note
    assert "at most one" not in note
    assert "stored text" not in note

    doc = (REPOSITORY / "docs" / "batteries" / "admin-assistant.md").read_text(
        encoding="utf-8"
    )
    auto_row = next(
        line for line in doc.splitlines() if line.startswith("| **Auto** |")
    ).lower()
    assert "without asking" in auto_row
    assert "at most one" not in doc.lower()
    assert "after a tool result containing stored text" not in doc.lower()


# ------------------------------------------------- the held card, over HTTP


def delete_soup() -> tuple[str, Any]:
    return call(
        "change",
        way="query",
        step="delete",
        collection="consent_recipes",
        filter={"title": "soup"},
    )


async def test_a_held_delete_is_kept_and_made_once_when_approved(
    make_embedded_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    script(delete_soup(), say("The delete waits for you."))
    client = await make_embedded_client({"assistant": True}, models=[Recipe])

    async def send(path: str, **form: str) -> httpx2.Response:
        return await client.post(path, data=form, headers=EMBEDDED_TOKEN)

    await send("/assistant/mode", mode="auto", agreed="yes")
    answered = await send("/assistant/ask", text="drop the soup")
    assert "The delete waits for you." in answered.text
    assert "I need your approval to change" in answered.text
    recipes = data["consent_recipes"]
    assert await recipes.count_documents({}) == 2
    row = await data["_beanie_admin_chats"].find_one()
    assert row is not None
    assert len(row["approvals"]) == 1
    (waiting,) = CALL_ID.findall(answered.text)[:1]
    done = await send("/assistant/decide", verdict="approve", call=waiting)
    assert done.status_code == 200
    assert await recipes.count_documents({"title": "soup"}) == 0
    log = data[journal_collection("_beanie_admin")]
    logged = await log.count_documents({})
    await recipes.insert_one({"title": "soup", "cook": "eve"})
    again = await send("/assistant/decide", verdict="approve", call=waiting)
    assert again.status_code == 400
    assert await recipes.count_documents({"title": "soup"}) == 1
    assert await log.count_documents({}) == logged


async def test_the_mode_stays_auto_while_a_held_change_waits(
    make_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    script(delete_soup(), say("The delete waits for you."))
    client = await make_client(models=[Recipe])
    await agree(client)
    answered = await post(client, "/assistant/ask", text="drop the soup")
    assert "The delete waits for you." in answered.text
    refused = await post(client, "/assistant/mode", mode="read")
    assert refused.status_code == 400
    assert pressed(refused.text) == "Auto"


def person(mode: Mode, *rights: Right) -> Principal:
    role = AccessRole(
        name="role",
        mode=mode,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY, Right.ASSISTANT, *rights}),
    )
    return Principal(name="pat", user_id="pat", roles=(role,))


async def test_a_held_change_cannot_be_approved_once_the_role_lost_write(
    make_embedded_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    script: Callable[..., ProviderScript],
) -> None:
    script(delete_soup(), say("The delete waits for you."))
    current = [person(Mode.FULL, Right.DELETE)]
    client = await make_embedded_client(
        {"assistant": True},
        models=[Recipe],
        auth=lambda _request: current[0],
    )
    await client.post(
        "/assistant/mode",
        data={"mode": "auto", "agreed": "yes"},
        headers=EMBEDDED_TOKEN,
    )
    asked = await client.post(
        "/assistant/ask", data={"text": "drop it"}, headers=EMBEDDED_TOKEN
    )
    assert "The delete waits for you." in asked.text
    current[0] = person(Mode.READ_ONLY)
    reader = csrf_from_html((await client.get("/")).text)
    decided = await client.post(
        "/assistant/decide",
        data={"verdict": "approve"},
        headers={"X-CSRF-Token": reader},
    )
    assert decided.status_code == 400
    assert "cannot be approved" in decided.text.lower()
    assert await data["consent_recipes"].count_documents({}) == 2
