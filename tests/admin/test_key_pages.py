"""Feature tests for the Keys page in local, embedded, and server modes."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._journal import journal_collection
from beanie.platform.access._presets import preset
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._key_pages import channel_ok, logged_provider
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._sessions import (
    login_csrf,
    session_key,
)
from tests.support.admin import (
    EMBEDDED_TOKEN,
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    person_id,
    session_cookie_of,
)
from tests.support.admin import (
    KEY as START_KEY,
)
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(START_KEY)}
PASSWORD = "a long password"
SERVER = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=False,
    assistant=True,
)
KEY = "sk-ant-api-0123456789abcdef"
ENV_KEY = "sk-from-env-0123456789ab"


@pytest.fixture(autouse=True)
def environment(monkeypatch: Any) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    for name in ("OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)


async def post(client: AdminClient, path: str, **data: str) -> httpx2.Response:
    return await client.post(path, data=data, headers=TOKEN)


# ---------------------------------------------------------------- local mode


async def test_the_page_shows_the_two_sources_and_nothing_else(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    page = await client.get("/keys")
    assert page.status_code == 200
    assert "ANTHROPIC_API_KEY" in page.text
    assert ENV_KEY not in page.text
    assert "...89ab" in page.text
    assert 'href="/keys"' in (await client.get("/")).text


async def test_keys_page_shows_only_configured_providers_and_header_add_control(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    html = (await client.get("/keys")).text
    title_row = html.split('class="title-row"')[1].split('<p class="muted">')[
        0
    ]
    assert "+ Add key" in title_row
    tbody = html.split("<tbody>")[1].split("</tbody>")[0]
    assert "anthropic" in tbody
    assert "openai" not in tbody
    assert "mistral" not in tbody
    assert "no key" not in tbody
    assert "<select " in html
    assert 'name="provider"' in html
    assert '<option value="openai">' in html
    assert '<option value="anthropic">' in html


async def test_keys_page_shows_compact_empty_state_when_no_keys_configured(
    make_client: Callable[..., Any], monkeypatch: Any
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    client = await make_client()
    html = (await client.get("/keys")).text
    assert "No AI provider keys configured yet." in html
    assert "<table" not in html
    assert "+ Add key" in html
    assert "<select " in html
    assert 'name="provider"' in html


async def test_a_key_never_comes_back(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    responses = [
        await post(client, "/keys/add", provider="openai", key=KEY),
        await post(client, "/keys/add", provider="Bad Name", key=KEY),
        await post(client, "/keys/add", provider="openai", key="short"),
        await post(client, "/keys/add", provider="mistral", key=KEY),
        await client.get("/keys"),
    ]
    for response in responses:
        assert KEY not in response.text
        assert KEY not in json.dumps(dict(response.headers))
    stored = json.dumps(
        [
            d
            for name in ("_beanie_admin", journal_collection("_beanie_admin"))
            async for d in scratch_db[name].find({})
        ],
        default=str,
    )
    assert KEY not in stored


async def test_a_key_for_this_session_is_kept_in_memory_only_in_local_mode(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    added = await post(client, "/keys/add", provider="openai", key=KEY)
    assert added.status_code == 303
    page = await client.get("/keys")
    assert "...cdef" in page.text
    assert "this session" in page.text
    keys = client.app.state.admin.keys
    found = await keys.resolve((None, csrf_token(START_KEY)), "openai")
    assert found is not None
    assert found.reveal() == KEY
    assert [
        d
        for name in ("_beanie_admin", journal_collection("_beanie_admin"))
        async for d in scratch_db[name].find({})
    ] == []
    await post(client, "/keys/delete", provider="openai")
    assert "...cdef" not in (await client.get("/keys")).text


async def test_removing_a_key_that_is_not_there_is_not_an_error(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    reply = await post(client, "/keys/delete", provider="openai")
    assert reply.status_code == 303
    assert reply.headers["location"].endswith("done=key-deleted")


async def test_a_bad_provider_name_or_key_is_refused_with_a_message(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    name = await post(client, "/keys/add", provider="Bad Name", key=KEY)
    assert name.status_code == 400
    assert "provider name" in name.text
    short = await post(client, "/keys/add", provider="openai", key="short")
    assert short.status_code == 400
    assert "characters" in short.text


async def test_a_change_needs_the_csrf_token(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    response = await client.post(
        "/keys/add", data={"provider": "openai", "key": KEY}
    )
    assert response.status_code == 403


async def test_a_notice_in_the_address_cannot_say_anything_it_likes(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    page = await client.get("/keys?done=Your+session+ended%2C+log+in+again")
    assert "log in again" not in page.text
    assert "saved" in (await client.get("/keys?done=key-saved")).text.lower()


@pytest.mark.parametrize(
    "scheme, run, secure_cookies, allowed",
    [
        ("https", RunMode.SERVER, True, True),
        ("http", RunMode.SERVER, True, False),
        ("http", RunMode.EMBEDDED, True, False),
        ("http", RunMode.SERVER, False, True),
        ("http", RunMode.LOCAL, True, True),
    ],
)
def test_a_key_goes_over_https_in_the_shared_modes(
    scheme: str, run: RunMode, secure_cookies: bool, allowed: bool
) -> None:
    assert channel_ok(scheme, run, secure_cookies) is allowed


async def test_a_key_sent_in_the_clear_is_refused(
    make_embedded_client: Callable[..., Any],
) -> None:
    client = await make_embedded_client(config_options={"assistant": True})
    refused = await client.post(
        "/keys/add",
        data={"provider": "openai", "key": KEY},
        headers=EMBEDDED_TOKEN,
    )
    assert refused.status_code == 400
    assert "HTTPS" in refused.text
    assert KEY not in refused.text


@pytest.mark.parametrize(
    "typed,logged",
    [
        ("anthropic", "anthropic"),
        ("sk-ant-api03-0123456789abcdef0123456789", "?"),
        ("two words", "?"),
        ("", "?"),
    ],
)
def test_only_a_real_provider_name_goes_to_the_edit_log(
    typed: str, logged: str
) -> None:
    assert logged_provider(typed) == logged


# --------------------------------------------------------------- server mode


@pytest.fixture
async def people(scratch_db: AsyncDatabase[Any]) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    editor = preset("editor").role("editor")
    await accounts.create_role(editor)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user("ed", [editor.name], password=PASSWORD)


@pytest.fixture
async def panel(
    make_client: Callable[..., Any], people: None
) -> AsyncIterator[Callable[..., Any]]:
    apps: dict[str, Any] = {}
    async with AsyncExitStack() as stack:

        async def visit(
            name: str, config: AdminConfig | None = None
        ) -> AdminClient:
            if "app" not in apps:
                made = await make_client(config or SERVER, signed_in=False)
                apps["app"] = made.app
            client = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=apps["app"]),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                )
            )
            client.app = apps["app"]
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


async def who_of(client: AdminClient, name: str) -> tuple[str, str]:
    """The person and session as the panel keeps what it holds for them."""
    accounts = await client.app.state.admin.accounts()
    found = await accounts.find_session(
        client.cookies[session_cookie_of(client.app)]
    )
    assert found is not None
    return found.user.id, session_key(found.session_id)


async def test_every_person_has_their_own_session_keys(
    panel: Callable[..., Any],
) -> None:
    root = await panel("root")
    ed = await panel("ed")
    await root.post("/keys/add", data={"provider": "openai", "key": KEY})
    assert "...cdef" in (await root.get("/keys")).text
    assert "...cdef" not in (await ed.get("/keys")).text
    again = await panel("root")
    assert "...cdef" not in (await again.get("/keys")).text


async def test_changes_are_in_the_edit_log_without_any_key(
    panel: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await panel("root")
    await client.post("/keys/add", data={"provider": "openai", "key": KEY})
    await client.post("/keys/delete", data={"provider": "openai"})
    entries = [
        d
        async for d in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False}
        )
    ]
    assert sorted(e["action"] for e in entries) == ["key.add", "key.delete"]
    person = await person_id(client, "root")
    assert all(e["user"] == person for e in entries)
    assert [
        e["detail"].get("provider")
        for e in entries
        if e["action"] == "key.add"
    ] == ["openai"]
    assert KEY not in json.dumps(entries, default=str)


async def test_a_refused_key_says_what_to_do_next(
    panel: Callable[..., Any],
) -> None:
    client = await panel("root")
    refused = await client.post(
        "/keys/add", data={"provider": "openai", "key": "short"}
    )
    assert refused.status_code == 400
    assert "not 5. Copy the whole key from your provider" in refused.text
    assert "type it again" in refused.text


async def test_a_change_that_cannot_be_logged_is_refused_with_hint(
    panel: Callable[..., Any], refuse_edit_log: Callable[[str | None], Any]
) -> None:
    root = await panel("root")
    await refuse_edit_log(None)
    refused = await root.post(
        "/keys/add", data={"provider": "openai", "key": KEY}
    )
    assert refused.status_code == 400
    assert "the edit log cannot be written" in refused.text
    assert "needs the right to write the collection" in refused.text
    assert KEY not in refused.text
    assert "...cdef" not in (await root.get("/keys")).text


async def test_logging_out_forgets_the_keys_of_that_session(
    panel: Callable[..., Any],
) -> None:
    client = await panel("root")
    keys = client.app.state.admin.keys
    who = await who_of(client, "root")
    await client.post("/keys/add", data={"provider": "openai", "key": KEY})
    assert await keys.resolve(who, "openai") is not None
    await client.post("/logout")
    assert await keys.resolve(who, "openai") is None


async def test_logging_out_without_being_signed_in_is_refused(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(SERVER, signed_in=False)
    reply = await client.post(
        "/logout", headers={"x-csrf-token": login_csrf(SERVER_SECRET)}
    )
    assert reply.status_code == 401
    assert "Traceback" not in reply.text


async def test_the_edit_log_says_how_each_change_went(
    panel: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await panel("root")
    await client.post("/keys/add", data={"provider": "openai", "key": KEY})
    await client.post(
        "/keys/add", data={"provider": "mistral", "key": "short"}
    )
    entries = {
        e["detail"]["provider"]: e["status"]
        async for e in scratch_db[journal_collection("_beanie_admin")].find(
            {"action": "key.add"}
        )
    }
    assert entries == {"openai": "done", "mistral": "failed"}


async def test_the_keys_page_says_delete(panel: Callable[..., Any]) -> None:
    client = await panel("root")
    await client.post("/keys/add", data={"provider": "openai", "key": KEY})
    page = (await client.get("/keys")).text
    assert ">Delete<" in page
    assert ">Remove<" not in page
    response = await client.post("/keys/delete", data={"provider": "openai"})
    assert response.headers["location"].endswith("done=key-deleted")
    assert (
        "The key was deleted."
        in (await client.get(response.headers["location"])).text
    )
