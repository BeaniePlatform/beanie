"""Feature tests: every owner key of the panel is the id of the person, so a
renamed person keeps their keys, chats, saved queries, notebooks and journal
entries, in server mode as in embedded mode."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._common import who, who_of
from beanie.platform.admin._security import SCOPE_PRINCIPAL
from beanie.platform.admin._sessions import (
    login_csrf,
    session_key,
)
from beanie.platform.admin._shell import keeper_of, viewer_of
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    session_cookie_of,
)
from tests.support.database import init_on
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
SERVER = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=False,
    assistant=True,
)
SECRET_KEY = "sk-ant-api-0123456789abcdef"
COUNT = {"collection": "parcels", "pipeline": [{"$count": "n"}]}


class Parcel(Document):
    label: str = ""

    class Settings:
        name = "parcels"


def request_of(principal: Principal) -> Any:
    return SimpleNamespace(scope={SCOPE_PRINCIPAL: principal})


def test_a_renamed_person_has_the_same_keys_in_every_mode() -> None:
    before = Principal.of("ann", [ADMINISTRATOR], user_id="uid-1")
    after = Principal.of("anna", [ADMINISTRATOR], user_id="uid-1")
    other = Principal.of("ann", [ADMINISTRATOR], user_id="uid-2")
    for entered in ("cookie", "site", "bearer"):
        a = request_of(before.model_copy(update={"entered": entered}))
        b = request_of(after.model_copy(update={"entered": entered}))
        c = request_of(other.model_copy(update={"entered": entered}))
        assert who(a) == who(b) == "uid-1"
        assert who(c) == "uid-2"
        assert who_of(a) == who_of(b)
        assert viewer_of(a)["user"] == viewer_of(b)["user"] == "uid-1"
        assert keeper_of(a, set())["user"] == "uid-1"


def test_the_name_to_show_stays_the_name_of_the_person() -> None:
    renamed = request_of(
        Principal.of("anna", [ADMINISTRATOR], user_id="uid-1")
    )
    kept = keeper_of(renamed, set())
    assert kept["user"] == "uid-1"
    assert kept["owner_name"] == "anna"


@pytest.fixture
async def people(scratch_db: AsyncDatabase[Any]) -> Accounts:
    await init_on(scratch_db, Parcel)
    await Parcel(label="first").insert()
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    return accounts


@pytest.fixture
async def panel(
    make_client: Callable[..., Any], people: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    async with AsyncExitStack() as stack:

        async def visit(name: str) -> AdminClient:
            made = await make_client(SERVER, signed_in=False, models=[Parcel])
            client = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=made.app),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                )
            )
            client.app = made.app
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


async def rename(accounts: Accounts, old: str, new: str) -> str:
    doc = await accounts._models.user.find_one({"name": old})
    assert doc is not None
    await doc.set({"name": new})
    return str(doc.id)


async def test_a_session_key_and_a_saved_query_stay_with_a_renamed_person(
    panel: Callable[..., Any], people: Accounts
) -> None:
    client = await panel("ann")
    await client.post(
        "/keys/add", data={"provider": "openai", "key": SECRET_KEY}
    )
    saved = await client.post(
        "/c/parcels/query/save",
        data={"q": json.dumps(COUNT), "name": "all_parcels"},
    )
    assert saved.status_code == 303
    await rename(people, "ann", "anna")
    assert "...cdef" in (await client.get("/keys")).text
    assert "all_parcels" in (await client.get("/c/parcels/query")).text
    keys = client.app.state.admin.keys
    found = await people.find_session(
        client.cookies[session_cookie_of(client.app)]
    )
    assert found is not None
    person = found.user.id
    assert await keys.resolve(
        (person, session_key(found.session_id)), "openai"
    )


async def test_the_journal_names_the_person_by_id_after_a_rename(
    panel: Callable[..., Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await panel("ann")
    person = await rename(people, "ann", "anna")
    await client.post(
        "/keys/add", data={"provider": "openai", "key": SECRET_KEY}
    )
    entries = [
        d
        async for d in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False}
        )
    ]
    assert [e["user"] for e in entries] == [person]
