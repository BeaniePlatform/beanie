"""The Security log page lists the entries about people and rights, newest first, for administrators only."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from bson import ObjectId
from pymongo import AsyncMongoClient, monitoring
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts, people_collections
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    open_admin_client,
)
from tests.support.database import (
    dsn_with_database,
    init_on,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
STORE = "_beanie_admin"
PATH = "/admin/security"


class Item(Document):
    name: str = ""

    class Settings:
        name = "items"


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, Item, skip_indexes=True)
    return (Item,)


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    manager = AccessRole(
        name="manager",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=frozenset(
            {
                Right.READ,
                Right.QUERY,
                Right.EDIT,
                Right.MANAGE_USERS,
                Right.MANAGE_TOKENS,
                Right.APPROVE_ACCOUNTS,
            }
        ),
    )
    await found.create_role(manager)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("mia", [manager.name], password=PASSWORD)
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[[], Any]]:
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start() -> AdminClient:
            if not first:
                options = AdminConfig(
                    run=RunMode.SERVER,
                    secret=SERVER_SECRET,
                    secure_cookies=False,
                )
                first.append(await make_client(options, signed_in=False))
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

        yield start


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


async def write(
    db: AsyncDatabase[Any], action: str, *, security: bool, days_ago: int = 0
) -> None:
    journal = Journal(db, STORE)
    entry = await journal.begin(
        action=action,
        collection="",
        doc_ids=[],
        detail={"email": f"{action}@corp.example"},
        user="root",
        security=security,
    )
    await journal.finish(entry, ok=True, affected=1)
    await db[journal_collection(STORE)].update_one(
        {"_id": entry},
        {
            "$set": {
                "at": dt.datetime.now(dt.UTC) - dt.timedelta(days=days_ago)
            }
        },
    )


async def test_an_administrator_sees_the_security_entries_newest_first(
    server: Callable[[], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await write(scratch_db, "approve_account", security=True, days_ago=3)
    await write(scratch_db, "reject_account", security=True, days_ago=1)
    await write(scratch_db, "update", security=False)
    root = await logged_in(server, "root")
    page = await root.get(PATH)
    assert page.status_code == 200
    text = page.text
    assert text.index("reject_account") < text.index("approve_account")
    assert "reject_account@corp.example" in text
    assert "root" in text
    assert ">update<" not in text


async def test_an_entry_far_older_than_the_journal_span_is_listed(
    server: Callable[[], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await write(scratch_db, "history_retain", security=True, days_ago=2000)
    root = await logged_in(server, "root")
    assert "history_retain" in (await root.get(PATH)).text


async def test_a_person_who_is_not_an_administrator_is_refused(
    server: Callable[[], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await write(scratch_db, "approve_account", security=True)
    mia = await logged_in(server, "mia")
    reply = await mia.get(PATH)
    assert reply.status_code == 403
    assert "approve_account" not in reply.text
    assert "administrators" in reply.text


async def test_the_menu_shows_the_page_to_administrators_only(
    server: Callable[[], Any],
) -> None:
    root = await logged_in(server, "root")
    assert f'href="{PATH}"' in (await root.get("/admin/tokens")).text
    mia = await logged_in(server, "mia")
    assert f'href="{PATH}"' not in (await mia.get("/admin/tokens")).text


async def test_an_empty_log_says_so(server: Callable[[], Any]) -> None:
    root = await logged_in(server, "root")
    page = await root.get(PATH)
    assert page.status_code == 200
    assert "No entries" in page.text


class FindCounter(monitoring.CommandListener):
    """Counts the finds a client sends (the public command monitoring)."""

    def __init__(self) -> None:
        self.finds = 0

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "find":
            self.finds += 1

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        """Nothing to do: a find counts when it is sent."""

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        """Nothing to do: a find counts when it is sent."""


async def put(db: AsyncDatabase[Any], count: int, **fields: Any) -> None:
    now = dt.datetime.now(dt.UTC)
    await db[journal_collection(STORE)].insert_many(
        [
            {
                "security": True,
                "at": now - dt.timedelta(seconds=number),
                "user": "root",
                "via": "panel",
                "action": f"act_{number:03d}",
                "collection": "",
                "doc_ids": [],
                "detail": {},
                "status": "done",
                **fields,
            }
            for number in range(count)
        ]
    )


async def test_a_row_shows_who_through_which_door_and_a_failure(
    server: Callable[[], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await put(scratch_db, 1, user="root", via="mcp", status="failed")
    await put(
        scratch_db, 1, user=None, via=None, action="by_nobody", detail=None
    )
    root = await logged_in(server, "root")
    text = (await root.get(PATH)).text
    assert '<span class="token-name">root</span>' in text
    assert '<span class="text-2">mcp</span>' in text
    assert "failed" in text
    assert "None" not in text


async def test_a_damaged_row_is_one_flagged_line_and_the_page_answers(
    server: Callable[[], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await put(scratch_db, 2)
    journal = scratch_db[journal_collection(STORE)]
    await journal.insert_many(
        [
            {"security": True, "action": "no_time", "status": "done"},
            {
                "security": True,
                "at": dt.datetime.now(dt.UTC),
                "stray": 1,
                "action": "stray_field",
                "collection": "",
                "status": "done",
            },
            {
                "security": True,
                "at": dt.datetime.now(dt.UTC),
                "action": "no_via",
                "collection": "",
                "via": None,
            },
        ]
    )
    root = await logged_in(server, "root")
    response = await root.get(PATH)
    assert response.status_code == 200
    assert response.text.count("damaged row") == 3
    assert "act_000" in response.text
    assert "act_001" in response.text
    for secret in ("no_time", "stray_field", "no_via"):
        assert secret not in response.text


async def test_a_long_detail_is_cut_and_one_of_the_limit_is_not(
    server: Callable[[], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    exact = "x" * (160 - len("k: "))
    await put(scratch_db, 1, action="exact", detail={"k": exact})
    await put(scratch_db, 1, action="longer", detail={"k": exact + "y"})
    root = await logged_in(server, "root")
    text = (await root.get(PATH)).text
    assert f"k: {exact}</span>" in text
    assert f"k: {exact}y" not in text
    assert f"k: {exact[:-3]}...</span>" in text


async def test_only_the_newest_two_hundred_entries_are_listed(
    server: Callable[[], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await put(scratch_db, 200)
    root = await logged_in(server, "root")
    full = (await root.get(PATH)).text
    assert "act_199" in full
    assert "Only the newest" not in full
    await put(scratch_db, 1, action="act_oldest", at=dt.datetime(2020, 1, 1))
    more = (await root.get(PATH)).text
    assert "act_199" in more
    assert "act_oldest" not in more
    assert "Only the newest 200 entries are shown." in more


async def test_a_log_that_cannot_be_read_says_so_and_lists_nothing() -> None:
    app_name = unique_app_name()
    db_name = unique_database_name("security_log_down")
    counter = FindCounter()
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        dsn_with_database(db_name, appName=app_name),
        event_listeners=[counter],
    )
    try:
        db = mongo[db_name]
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        await accounts.create_user(
            "root", [ADMINISTRATOR.name], password=PASSWORD
        )
        await put(db, 1)
        config = AdminConfig(
            run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
        )
        async with open_admin_client(
            db, config=config, signed_in=False
        ) as client:
            signed = await client.post(
                "/login",
                data={"username": "root", "password": PASSWORD},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert signed.status_code == 303
            assert (await client.get(PATH)).status_code == 200
            counter.finds = 0
            assert (await client.get(PATH)).status_code == 200
            # every find of a request but the last is a check of the sign-in:
            # the last one reads the log
            before_the_log = counter.finds - 1
            async with failpoint(
                mongo,
                mode={"skip": before_the_log},
                data={
                    "failCommands": ["find"],
                    "errorCode": 11600,
                    "appName": app_name,
                },
            ):
                reply = await client.get(PATH)
        assert reply.status_code == 503
        assert "act_000" not in reply.text
        assert "Only the newest" not in reply.text
        assert "the history cannot be read" in reply.text
    finally:
        await mongo.drop_database(db_name)
        await mongo.close()


async def rename(
    accounts: Accounts, db: AsyncDatabase[Any], old: str, new: str
) -> str:
    """Give a person a new name in the database; return their id."""
    person = await accounts.get_user(old)
    assert person.id is not None
    await db[people_collections()[0]].update_one(
        {"_id": ObjectId(person.id)}, {"$set": {"name": new}}
    )
    return person.id


async def write_by(
    db: AsyncDatabase[Any], user: str, doc_id: Any = None
) -> None:
    journal = Journal(db, STORE)
    entry = await journal.begin(
        action="update",
        collection="items" if doc_id is not None else "",
        doc_ids=[] if doc_id is None else [doc_id],
        detail={"changes": {}},
        user=user,
        security=doc_id is None,
    )
    await journal.finish(entry, ok=True, affected=1)


async def test_the_security_log_shows_the_current_name_of_a_renamed_person(
    server: Callable[[], Any],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    mia = (await accounts.get_user("mia")).id
    assert mia is not None
    await write_by(scratch_db, mia)
    await rename(accounts, scratch_db, "mia", "maria")
    root = await logged_in(server, "root")
    text = (await root.get(PATH)).text
    assert '<span class="token-name">maria</span>' in text
    assert mia not in text
    stored = await scratch_db[journal_collection(STORE)].find_one(
        {"action": "update"}
    )
    assert stored is not None
    assert stored["user"] == mia


async def test_the_security_log_shows_the_id_of_a_removed_person(
    server: Callable[[], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    gone = str(ObjectId())
    await write_by(scratch_db, gone)
    root = await logged_in(server, "root")
    text = (await root.get(PATH)).text
    assert f'<span class="token-name">{gone}</span>' in text


async def test_the_history_tab_shows_the_current_name_of_a_renamed_person(
    server: Callable[[], Any],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    doc_id = (
        await scratch_db["items"].insert_one({"name": "pen"})
    ).inserted_id
    mia = (await accounts.get_user("mia")).id
    assert mia is not None
    gone = str(ObjectId())
    await write_by(scratch_db, mia, doc_id)
    await write_by(scratch_db, gone, doc_id)
    await rename(accounts, scratch_db, "mia", "maria")
    root = await logged_in(server, "root")
    page = await root.get(f"/c/items/d/{doc_id}?view=history")
    assert page.status_code == 200
    assert "maria" in page.text
    assert mia not in page.text
    assert gone in page.text
    stored = await scratch_db[journal_collection(STORE)].find_one(
        {"user": mia, "collection": "items"}
    )
    assert stored is not None


async def test_the_history_tab_shows_via_and_token_for_mcp_entries(
    server: Callable[[], Any],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    doc_id = (
        await scratch_db["items"].insert_one({"name": "notebook"})
    ).inserted_id
    mia = (await accounts.get_user("mia")).id
    assert mia is not None
    journal = Journal(scratch_db)
    mcp_token_entry = await journal.begin(
        action="update",
        collection="items",
        doc_ids=[doc_id],
        detail={"changes": {"name": {"changed": True}}},
        user=mia,
        via="mcp",
        token="ci-bot",
    )
    await journal.finish(mcp_token_entry, ok=True, affected=1)
    mcp_local_entry = await journal.begin(
        action="update",
        collection="items",
        doc_ids=[doc_id],
        detail={"changes": {"name": {"changed": True}}},
        user=mia,
        via="mcp",
    )
    await journal.finish(mcp_local_entry, ok=True, affected=1)
    panel_entry = await journal.begin(
        action="update",
        collection="items",
        doc_ids=[doc_id],
        detail={"changes": {"name": {"changed": True}}},
        user=mia,
        via="panel",
    )
    await journal.finish(panel_entry, ok=True, affected=1)

    root = await logged_in(server, "root")
    page = await root.get(f"/c/items/d/{doc_id}?view=history")
    assert page.status_code == 200
    assert "via mcp" in page.text
    assert "ci-bot" in page.text
    assert "via panel" in page.text
    assert "None" not in page.text
    assert "()" not in page.text


async def test_the_history_tab_escapes_token_name_and_handles_damaged_row(
    server: Callable[[], Any],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    token_doc_id = (
        await scratch_db["items"].insert_one({"name": "ruler"})
    ).inserted_id
    damaged_doc_id = (
        await scratch_db["items"].insert_one({"name": "eraser"})
    ).inserted_id
    mia = (await accounts.get_user("mia")).id
    assert mia is not None
    journal = Journal(scratch_db)
    entry = await journal.begin(
        action="update",
        collection="items",
        doc_ids=[token_doc_id],
        detail={"changes": {}},
        user=mia,
        via="mcp",
        token="<script>alert(1)</script>",
    )
    await journal.finish(entry, ok=True, affected=1)
    await scratch_db[journal_collection(STORE)].insert_one(
        {
            "security": False,
            "collection": "items",
            "doc_ids": [damaged_doc_id],
            "action": "broken",
            "status": "done",
        }
    )

    root = await logged_in(server, "root")
    token_page = await root.get(f"/c/items/d/{token_doc_id}?view=history")
    assert token_page.status_code == 200
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in token_page.text
    assert "<script>alert(1)</script>" not in token_page.text

    damaged_page = await root.get(f"/c/items/d/{damaged_doc_id}?view=history")
    assert damaged_page.status_code == 200
    assert "damaged row" in damaged_page.text
    assert "via " not in damaged_page.text
    assert "via panel" not in damaged_page.text


def test_admin_models_docs_clarifies_model_admin_requires_own_app() -> None:
    from tests.support.process import REPOSITORY

    admin_models_doc = (
        REPOSITORY / "docs/batteries/admin-models.md"
    ).read_text(encoding="utf-8")
    section_marker = "## Your models: `ModelAdmin`"
    assert section_marker in admin_models_doc
    after_heading = admin_models_doc.split(section_marker, 1)[1]
    intro = after_heading.split("```", 1)[0]
    assert "beanie admin" in intro
    assert "beanie generate app" in intro
    assert "default" in intro.lower()
