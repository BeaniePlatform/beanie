"""The chats of the assistant: several per person, a store that is in memory
in the local run and in the database in the shared runs, a time to live, and
the controls to drop one chat or clear them all."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase

import beanie.exceptions
from beanie import Document
from beanie._odm import process_state
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError, AssistantError
from beanie.platform.access import Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._assistant import Chat
from beanie.platform.admin._assistant_pages import span_words
from beanie.platform.admin._chat_store import (
    MAX_CHATS,
    MemoryChatStore,
    MongoChatStore,
    keep,
    record_for,
    working,
)
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import KEY as START_KEY
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    SessionClient,
    csrf_from_html,
    open_admin_client,
)
from tests.support.database import init_on
from tests.support.servers import LOCALHOST, Request, closed_dsn, http_server

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(START_KEY)}
PASSWORD = "a long password"
SERVER = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=False,
    assistant=True,
)
CHAT_ID = re.compile(r"assistant/panel\?chat=([0-9a-f]{24})")
CALL_ID = re.compile(r'name="call" value="([^"]+)"')
START = dt.datetime(2030, 1, 1, tzinfo=dt.UTC)


class ChatNote(Document):
    text: str

    class Settings:
        name = "chat_notes"


def _completion(model: str, message: dict[str, Any], reason: str) -> Any:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1700000000,
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": reason}],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        },
    }


@pytest.fixture
async def provider(monkeypatch: Any) -> AsyncIterator[list[dict[str, Any]]]:
    """A real local HTTP server that answers every question with the words
    `answer to: <the question>`; a question that says `change` asks for a
    change first. Yields the list of the requests it saw."""
    seen: list[dict[str, Any]] = []

    def handle(request: Request) -> tuple[int, Any]:
        payload = json.loads(request.body.decode("utf-8"))
        seen.append(payload)
        messages = payload["messages"]
        last = messages[-1]
        model = payload.get("model", "m")
        if last["role"] == "user" and "change" in last["content"]:
            arguments = {
                "way": "object",
                "step": "insert",
                "collection": "chat_notes",
                "documents": [{"text": "made by the assistant"}],
            }
            call = {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "change",
                    "arguments": json.dumps(arguments),
                },
            }
            return 200, _completion(
                model,
                {"role": "assistant", "content": None, "tool_calls": [call]},
                "tool_calls",
            )
        text = last["content"] if last["role"] == "user" else "done"
        return 200, _completion(
            model,
            {"role": "assistant", "content": f"answer to: {text}"},
            "stop",
        )

    async with http_server(handle) as base_url:
        monkeypatch.setenv("OLLAMA_BASE_URL", f"{base_url}/v1")
        yield seen


@pytest.fixture
async def data(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await init_on(scratch_db, ChatNote)
    return scratch_db


async def post(client: AdminClient, path: str, **form: str) -> httpx2.Response:
    return await client.post(path, data=form, headers=TOKEN)


def chat_ids(page: str) -> list[str]:
    return list(dict.fromkeys(CHAT_ID.findall(page)))


# ----------------------------------------------------------------- local run


async def test_a_person_has_several_chats_and_picks_one(
    make_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    client = await make_client(models=[ChatNote])
    await post(client, "/assistant/ask", text="first question")
    await post(client, "/assistant/new")
    second = await post(client, "/assistant/ask", text="second question")
    assert "second question" in second.text
    assert "first question" not in second.text.split('role="log"')[1]
    ids = chat_ids(second.text)
    assert len(ids) == 2
    newest, oldest = ids
    chosen = await client.get(f"/assistant/panel?chat={oldest}")
    log = chosen.text.split('role="log"')[1]
    assert "first question" in log
    assert "second question" not in log
    # a question goes to the chat the page shows
    await post(client, "/assistant/ask", text="third question", chat=oldest)
    again = await client.get(f"/assistant/panel?chat={oldest}")
    assert "third question" in again.text
    other = await client.get(f"/assistant/panel?chat={newest}")
    assert "third question" not in other.text


async def test_a_chat_is_dropped_alone_and_all_chats_are_cleared(
    make_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    client = await make_client(models=[ChatNote])
    await post(client, "/assistant/ask", text="first question")
    await post(client, "/assistant/new")
    page = await post(client, "/assistant/ask", text="second question")
    newest, oldest = chat_ids(page.text)
    dropped = await post(client, "/assistant/drop", chat=oldest)
    assert dropped.status_code == 200
    assert chat_ids(dropped.text) == [newest]
    gone = await client.get(f"/assistant/panel?chat={oldest}")
    assert "first question" not in gone.text
    cleared = await post(client, "/assistant/clear")
    assert cleared.status_code == 200
    assert chat_ids(cleared.text) == []
    assert "second question" not in cleared.text
    assert "second question" not in (await client.get("/assistant/panel")).text


async def test_a_new_chat_keeps_the_mode_the_person_chose(
    make_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    client = await make_client(models=[ChatNote])
    await post(client, "/assistant/mode", mode="auto", agreed="yes")
    fresh = await post(client, "/assistant/new")
    assert "Auto: changes run without asking" in fresh.text


async def test_a_chat_with_a_running_request_refuses_the_next_question(
    make_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    client = await make_client(models=[ChatNote])
    store = await client.app.state.admin.chat_store()
    busy = Chat(running=store.now() + dt.timedelta(minutes=1))
    await store.save(None, busy)
    refused = await post(
        client, "/assistant/ask", text="too soon", chat=busy.id
    )
    assert refused.status_code == 400
    assert "wait for the answer first" in refused.text
    assert provider == []


async def test_a_mode_the_role_no_longer_allows_is_read(
    make_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    client = await make_client(
        AdminConfig(key=START_KEY, history=False), models=[ChatNote]
    )
    store = await client.app.state.admin.chat_store()
    kept = Chat(mode="write")
    await store.save(None, kept)
    shown = await client.get(f"/assistant/panel?chat={kept.id}")
    assert 'value="read" aria-pressed="true"' in shown.text


async def test_the_local_run_keeps_chats_in_memory_and_writes_nothing(
    make_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    before = sorted(await data.list_collection_names())
    client = await make_client(models=[ChatNote])
    await post(client, "/assistant/ask", text="a question")
    await post(client, "/assistant/new")
    await post(client, "/assistant/ask", text="another question")
    assert sorted(await data.list_collection_names()) == before


# --------------------------------------------------------------- the stores


async def test_a_memory_chat_is_forgotten_after_its_time_to_live() -> None:
    now = [START]
    store = MemoryChatStore(ttl=dt.timedelta(minutes=5), clock=lambda: now[0])
    chat = Chat(id="a" * 24, created=START, touched=START)
    await store.save("ann", chat)
    now[0] = START + dt.timedelta(minutes=4)
    assert [s.id for s in await store.sessions("ann")] == [chat.id]
    await store.save("ann", chat)
    now[0] = START + dt.timedelta(minutes=8, seconds=59)
    assert [s.id for s in await store.sessions("ann")] == [chat.id]
    now[0] = START + dt.timedelta(minutes=9)
    assert await store.sessions("ann") == []
    assert await store.get("ann", chat.id) is None


async def test_one_person_never_reaches_the_chat_of_another() -> None:
    store = MemoryChatStore(ttl=dt.timedelta(hours=1), clock=lambda: START)
    chat = Chat(id="b" * 24, created=START, touched=START)
    await store.save("ann", chat)
    assert await store.get("bob", chat.id) is None
    assert await store.sessions("bob") == []
    assert await store.drop("bob", chat.id) is False
    assert await store.clear("bob") == 0
    assert await store.get("ann", chat.id) is not None


async def test_a_person_with_too_many_chats_loses_the_oldest_idle_one() -> (
    None
):
    now = [START]
    store = MemoryChatStore(ttl=dt.timedelta(days=1), clock=lambda: now[0])
    first = Chat(created=START, touched=START)
    await store.save("ann", first)
    for _ in range(MAX_CHATS):
        now[0] += dt.timedelta(minutes=1)
        await store.save("ann", Chat(created=now[0], touched=now[0]))
    found = await store.sessions("ann")
    assert len(found) == MAX_CHATS
    assert first.id not in [s.id for s in found]


async def test_a_chat_that_is_running_is_busy_for_the_next_request() -> None:
    store = MemoryChatStore(ttl=dt.timedelta(hours=1), clock=lambda: START)
    chat = Chat(id="c" * 24, created=START, touched=START)
    async with working(store, "ann", chat):
        with pytest.raises(AssistantError, match="wait for the answer"):
            async with working(store, "ann", chat):
                raise AssertionError("a second request must not start")
    async with working(store, "ann", chat):
        assert chat.running is not None
    assert chat.running is None


async def test_a_lease_that_ran_out_does_not_keep_a_chat_busy() -> None:
    now = [START]
    store = MemoryChatStore(ttl=dt.timedelta(days=1), clock=lambda: now[0])
    chat = Chat(id="d" * 24, created=START, touched=START)
    async with working(store, "ann", chat):
        now[0] = START + dt.timedelta(hours=1)
        async with working(store, "ann", chat):
            assert chat.running is not None


async def test_the_database_store_is_shared_by_two_copies_of_it(
    scratch_db: AsyncDatabase[Any],
) -> None:
    ttl = dt.timedelta(hours=1)
    one = await MongoChatStore.open(scratch_db, "_chat_service", ttl)
    two = await MongoChatStore.open(scratch_db, "_chat_service", ttl)
    chat = Chat(provider="ollama", model="m", mode="write")
    chat.title = "a title"
    await one.save("ann", chat)
    seen = await two.get("ann", chat.id)
    assert seen is not None
    assert (seen.title, seen.provider, seen.mode) == (
        "a title",
        "ollama",
        "write",
    )
    assert await two.get("bob", chat.id) is None
    # the second copy loaded a chat that the first holds running
    held = await one.get("ann", chat.id)
    assert held is not None
    async with working(one, "ann", held):
        busy = await two.get("ann", chat.id)
        assert busy is not None
        with pytest.raises(AssistantError, match="wait for the answer"):
            async with working(two, "ann", busy):
                raise AssertionError("the chat is running on the first copy")
    assert await two.drop("ann", chat.id) is True
    assert await one.get("ann", chat.id) is None


async def test_the_database_store_makes_its_own_collection_and_expiry_index(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await MongoChatStore.open(
        scratch_db, "_chat_service", dt.timedelta(minutes=5)
    )
    assert "_chat_service_chats" in await scratch_db.list_collection_names()
    indexes = await scratch_db["_chat_service_chats"].index_information()
    ttl = [i for i in indexes.values() if "expireAfterSeconds" in i]
    assert [i["expireAfterSeconds"] for i in ttl] == [0]


async def test_a_chat_stored_in_the_database_expires_by_its_time_to_live(
    scratch_db: AsyncDatabase[Any],
) -> None:
    now = [START]
    store = await MongoChatStore.open(
        scratch_db,
        "_chat_service",
        dt.timedelta(minutes=5),
        clock=lambda: now[0],
    )
    chat = Chat(created=START, touched=START)
    await store.save("ann", chat)
    row = await scratch_db["_chat_service_chats"].find_one()
    assert row is not None
    assert row["expires"].replace(tzinfo=dt.UTC) == START + dt.timedelta(
        minutes=5
    )
    now[0] = START + dt.timedelta(minutes=6)
    assert await store.get("ann", chat.id) is None


async def test_a_stale_copy_cannot_take_the_mark_of_a_running_chat(
    scratch_db: AsyncDatabase[Any],
) -> None:
    store = await MongoChatStore.open(
        scratch_db, "_chat_service", dt.timedelta(hours=1)
    )
    chat = Chat()
    await store.save("ann", chat)
    stale = await store.get("ann", chat.id)
    assert stale is not None
    async with working(store, "ann", chat):
        with pytest.raises(AssistantError, match="wait for the answer"):
            async with working(store, "ann", stale):
                raise AssertionError("the mark is taken by the first request")
    assert stale.running is None


async def test_a_chat_changed_meanwhile_is_told_not_overwritten(
    scratch_db: AsyncDatabase[Any],
) -> None:
    store = await MongoChatStore.open(
        scratch_db, "_chat_service", dt.timedelta(hours=1)
    )
    chat = Chat()
    await store.save("ann", chat)

    async def request_while_another_writes() -> None:
        async with working(store, "ann", chat):
            other = await store.get("ann", chat.id)
            assert other is not None
            other.title = "someone else"
            await store.save("ann", other)

    with pytest.raises(AssistantError, match="changed somewhere else"):
        await request_while_another_writes()
    assert (await store.get("ann", chat.id)) is not None
    stale = Chat(id=chat.id, revision=chat.revision)
    with pytest.raises(AssistantError, match="changed somewhere else"):
        await keep(store, "ann", stale)


class RequestFailedError(Exception):
    pass


async def test_the_error_of_a_request_is_never_hidden_by_a_changed_chat(
    scratch_db: AsyncDatabase[Any],
) -> None:
    store = await MongoChatStore.open(
        scratch_db, "_chat_service", dt.timedelta(hours=1)
    )
    chat = Chat()
    await store.save("ann", chat)

    async def failing_request_while_another_writes() -> None:
        async with working(store, "ann", chat):
            other = await store.get("ann", chat.id)
            assert other is not None
            other.title = "someone else"
            await store.save("ann", other)
            raise RequestFailedError

    with pytest.raises(RequestFailedError):
        await failing_request_while_another_writes()
    assert chat.running is None


async def test_an_empty_question_is_a_message_and_not_a_crash(
    make_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    client = await make_client(models=[ChatNote])
    refused = await post(client, "/assistant/ask", text="  ")
    assert refused.status_code == 400
    assert "write a question first" in refused.text
    assert provider == []


async def test_a_chat_that_ran_out_while_a_request_worked_is_kept(
    scratch_db: AsyncDatabase[Any],
) -> None:
    store = await MongoChatStore.open(
        scratch_db, "_chat_service", dt.timedelta(hours=1)
    )
    chat = Chat()
    async with working(store, "ann", chat):
        await scratch_db["_chat_service_chats"].delete_many({})
    assert await scratch_db["_chat_service_chats"].count_documents({}) == 1
    assert (await store.get("ann", chat.id)) is not None


async def test_an_id_that_is_no_id_finds_nothing_in_the_database_store(
    scratch_db: AsyncDatabase[Any],
) -> None:
    store = await MongoChatStore.open(
        scratch_db, "_chat_service", dt.timedelta(hours=1)
    )
    assert await store.get("ann", "not an id") is None
    assert await store.drop("ann", "not an id") is False
    assert await store.clear("ann") == 0


async def test_the_database_store_keeps_the_newest_chats_of_a_person(
    scratch_db: AsyncDatabase[Any],
) -> None:
    now = [START]
    store = await MongoChatStore.open(
        scratch_db,
        "_chat_service",
        dt.timedelta(days=1),
        clock=lambda: now[0],
    )
    running = Chat()
    running.running = START + dt.timedelta(hours=1)
    await store.save("ann", running)
    first = Chat()
    now[0] += dt.timedelta(minutes=1)
    await store.save("ann", first)
    for _ in range(MAX_CHATS - 1):
        now[0] += dt.timedelta(minutes=1)
        await store.save("ann", Chat())
    # a chat that a request runs on is never the one that goes
    assert len(await store.sessions("ann")) == MAX_CHATS + 1
    now[0] += dt.timedelta(minutes=1)
    await store.save("ann", Chat())
    found = [s.id for s in await store.sessions("ann")]
    assert len(found) == MAX_CHATS + 1
    assert first.id not in found
    assert running.id in found
    # nor is it dropped by a person or cleared
    assert await store.drop("ann", running.id) is False
    assert await store.clear("ann") == MAX_CHATS
    assert [s.id for s in await store.sessions("ann")] == [running.id]
    assert await store.get("ann", None) is not None
    # the mark ends at its time: at that very moment the chat is free
    now[0] = START + dt.timedelta(hours=1)
    assert await store.drop("ann", running.id) is True


async def test_an_index_that_cannot_be_made_stops_the_start_with_a_hint(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["_chat_service_chats"].create_index(
        [("other", 1)], name="chat_expiry"
    )
    with pytest.raises(AccessError, match="could not make their indexes"):
        await MongoChatStore.open(
            scratch_db, "_chat_service", dt.timedelta(hours=1)
        )


def test_the_classes_of_the_chat_rows_are_kept_per_database_and_given_back(
    scratch_db: AsyncDatabase[Any],
) -> None:
    mine = record_for("_chat_one", scratch_db)
    assert record_for("_chat_one", scratch_db) is mine
    process_state.forget({mine})
    again = record_for("_chat_one", scratch_db)
    assert again is not mine
    # 16 pairs are kept: the 16th still holds the first, the 17th pushes it out
    others = [
        record_for(f"_chat_many_{number}", scratch_db) for number in range(15)
    ]
    assert record_for("_chat_one", scratch_db) is again
    record_for("_chat_last", scratch_db)
    assert record_for("_chat_many_0", scratch_db) is not others[0]


def test_a_span_is_said_in_its_largest_whole_unit() -> None:
    assert span_words(dt.timedelta(days=2)) == "2 days"
    assert span_words(dt.timedelta(hours=1)) == "1 hour"
    assert span_words(dt.timedelta(minutes=90)) == "90 minutes"
    assert span_words(dt.timedelta(seconds=90)) == "90 seconds"


# ---------------------------------------------------------------- the settings


def test_the_time_to_live_of_a_chat_is_a_setting_with_a_default() -> None:
    assert AdminConfig().assistant_chat_ttl == dt.timedelta(hours=1)
    kept = AdminConfig(assistant_chat_ttl=dt.timedelta(days=2))
    assert kept.assistant_chat_ttl == dt.timedelta(days=2)
    with pytest.raises(ValidationError, match="assistant_chat_ttl"):
        AdminConfig(assistant_chat_ttl=dt.timedelta(0))


def test_the_error_of_the_sticky_chat_is_gone() -> None:
    assert not hasattr(beanie.exceptions, "ChatElsewhereError")


# ---------------------------------------------------------------- server run


@pytest.fixture
async def people(scratch_db: AsyncDatabase[Any]) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user("bob", [ADMINISTRATOR.name], password=PASSWORD)


@pytest.fixture
async def pods(
    make_client: Callable[..., Any], people: None
) -> AsyncIterator[Callable[..., Any]]:
    """`visit(pod, name)`: a client of the person `name` on the panel process
    `pod`. Every pod is an app of its own over the same database."""
    apps: dict[str, Any] = {}
    async with AsyncExitStack() as stack:

        async def visit(
            pod: str, name: str, config: AdminConfig | None = None
        ) -> AdminClient:
            if pod not in apps:
                made = await make_client(
                    config or SERVER, signed_in=False, models=[ChatNote]
                )
                apps[pod] = made.app
            client = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=apps[pod]),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                )
            )
            client.app = apps[pod]
            signed = await client.post(
                "/login",
                data={"username": name, "password": PASSWORD},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert signed.status_code == 303
            page = await client.get("/")
            client.headers["x-csrf-token"] = csrf_from_html(page.text)
            return client

        yield visit


async def test_a_chat_of_the_server_run_is_seen_by_every_pod(
    pods: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    on_a = await pods("a", "ann")
    answered = await on_a.post("/assistant/ask", data={"text": "my question"})
    assert "answer to: my question" in answered.text
    (chat_id,) = chat_ids(answered.text)
    on_b = await pods("b", "ann")
    opened = await on_b.get("/assistant/panel")
    assert "my question" in opened.text
    assert "answer to: my question" in opened.text
    assert chat_ids(opened.text) == [chat_id]
    # the question after it goes on from the history of the chat
    await on_b.post("/assistant/ask", data={"text": "second", "chat": chat_id})
    assert "my question" in json.dumps(provider[-1]["messages"])
    back = await on_a.get(f"/assistant/panel?chat={chat_id}")
    assert "answer to: second" in back.text
    rows = await data["_beanie_admin_chats"].count_documents({})
    assert rows == 1


async def test_a_person_never_sees_the_chat_of_another(
    pods: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    ann = await pods("a", "ann")
    bob = await pods("a", "bob")
    answered = await ann.post("/assistant/ask", data={"text": "private words"})
    (chat_id,) = chat_ids(answered.text)
    seen = await bob.get("/assistant/panel")
    assert "private words" not in seen.text
    assert chat_ids(seen.text) == []
    chosen = await bob.get(f"/assistant/panel?chat={chat_id}")
    assert "private words" not in chosen.text
    await bob.post("/assistant/drop", data={"chat": chat_id})
    await bob.post("/assistant/clear")
    assert "private words" in (await ann.get("/assistant/panel")).text


async def test_a_change_waiting_on_one_pod_is_answered_on_another(
    pods: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    on_a = await pods("a", "ann")
    await on_a.post("/assistant/mode", data={"mode": "write"})
    waiting = await on_a.post("/assistant/ask", data={"text": "change it"})
    call = CALL_ID.search(waiting.text)
    assert call is not None
    on_b = await pods("b", "ann")
    shown = await on_b.get("/assistant/panel")
    assert call.group(1) in shown.text
    done = await on_b.post(
        "/assistant/decide",
        data={"verdict": "approve", "call": call.group(1)},
    )
    assert done.status_code == 200
    assert "another pod" not in done.text
    assert await data["chat_notes"].count_documents({}) == 1
    # it was answered once: the other pod has no change waiting any more
    stale = await on_a.post(
        "/assistant/decide", data={"verdict": "approve", "call": call.group(1)}
    )
    assert stale.status_code == 400
    assert await data["chat_notes"].count_documents({}) == 1


async def test_a_server_panel_with_the_assistant_off_has_no_chat_controls(
    pods: Callable[..., Any], data: AsyncDatabase[Any]
) -> None:
    config = SERVER.model_copy(update={"assistant": None})
    ann = await pods("a", "ann", config)
    for path in ("/assistant/drop", "/assistant/clear"):
        refused = await ann.post(path, data={"chat": "x"})
        assert refused.status_code == 403


async def test_the_chat_store_of_an_unreachable_database_says_so() -> None:
    async with open_admin_client(
        config=AdminConfig(
            run=RunMode.SERVER,
            secret=SERVER_SECRET,
            secure_cookies=False,
            assistant=True,
            connect_timeout_ms=200,
        ),
        uri=closed_dsn("unreachable_chats", timeout_ms=200),
        signed_in=False,
    ) as client:
        with pytest.raises(AccessError, match="database runs"):
            await client.app.state.admin.chat_store()


async def test_the_time_to_live_of_the_config_is_written_on_the_chat(
    pods: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    config = SERVER.model_copy(
        update={"assistant_chat_ttl": dt.timedelta(minutes=7)}
    )
    ann = await pods("a", "ann", config)
    await ann.post("/assistant/ask", data={"text": "hello"})
    row = await data["_beanie_admin_chats"].find_one()
    assert row is not None
    span = row["expires"] - row["touched"]
    assert span == dt.timedelta(minutes=7)


async def test_logging_out_keeps_the_chats_until_they_run_out(
    pods: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    ann = await pods("a", "ann")
    await ann.post("/assistant/ask", data={"text": "kept words"})
    await ann.post("/logout")
    again = await pods("a", "ann")
    assert "kept words" in (await again.get("/assistant/panel")).text
    await again.post("/assistant/clear")
    assert await data["_beanie_admin_chats"].count_documents({}) == 0


async def test_an_embedded_panel_keeps_the_chats_in_the_database(
    make_embedded_client: Callable[..., Any],
    data: AsyncDatabase[Any],
    provider: list[dict[str, Any]],
) -> None:
    client: SessionClient = await make_embedded_client(
        {"assistant": True},
        person=Principal(name="eve", user_id="eve", roles=(ADMINISTRATOR,)),
        models=[ChatNote],
    )
    answered = await client.post(
        "/assistant/ask",
        data={"text": "embedded words"},
        headers={"X-CSRF-Token": "session-of-the-client"},
    )
    assert "answer to: embedded words" in answered.text
    assert await data["_beanie_admin_chats"].count_documents({}) == 1
