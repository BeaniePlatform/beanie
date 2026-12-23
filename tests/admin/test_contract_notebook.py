"""Contract tests for the admin notebook in server mode when the notebook is off."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from html import unescape
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AdminSettingsError
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, NotebookMode, create_admin_app
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
)
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.contract

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


def _words(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    nb_reader = AccessRole(
        name="nb-reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
    )
    await found.create_role(nb_reader)
    await found.create_role(editor)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("ed", [editor.name], password=PASSWORD)
    await found.create_user("nb", [nb_reader.name], password=PASSWORD)
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start() -> AdminClient:
            if not first:
                first.append(await make_client(CONFIG, signed_in=False))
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


async def _logged_in(
    server: Callable[..., Any], name: str
) -> tuple[AdminClient, str]:
    client: AdminClient = await server()
    response = await client.post(
        "/login",
        data={"username": name, "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert response.status_code == 303, name
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client, _words(page.text)


@pytest.mark.parametrize("who", ["root", "ed", "nb"])
async def test_NBK_NO_01_with_the_notebook_off_everybody_gets_one_answer(
    server: Callable[..., Any], who: str
) -> None:
    client, _ = await _logged_in(server, who)
    got = await client.get("/notebook")
    posted = await client.post("/notebook", data={"title": "x"})
    assert got.status_code == 403
    assert posted.status_code == 403
    page = _words(got.text)
    assert "The notebook is off." in page
    assert 'notebook = "container"' in page
    assert "notebook runner" in page
    assert "notebook = true" not in page


async def test_NBK_NO_03_embedded_mode_with_notebook_off_advises_container_and_runner(
    make_client: Callable[..., Any],
) -> None:
    user = Principal(
        name="root",
        user_id="root",
        roles=(
            AccessRole(
                name="nb-reader",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights={Right.READ, Right.NOTEBOOK},
                notebook_login="analysts",
            ),
        ),
    )
    embedded = AdminConfig(run=RunMode.EMBEDDED, secret=SERVER_SECRET)
    client = await make_client(embedded, auth=lambda request: user)
    got = await client.get("/notebook")
    assert got.status_code == 403
    page = _words(got.text)
    assert "The notebook is off." in page
    assert 'notebook = "container"' in page
    assert "notebook runner" in page
    assert "notebook = true" not in page


@pytest.mark.parametrize("who", ["root", "ed", "nb"])
async def test_NBK_NO_02_with_the_notebook_off_there_is_no_link_in_the_menu(
    server: Callable[..., Any], who: str
) -> None:
    _, menu = await _logged_in(server, who)
    assert "Notebook" not in menu


def test_NBK_Q_01_the_hint_names_a_value_that_the_server_mode_refuses(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """`NotebookMode.LOCAL` is refused outside the local run mode."""
    config = AdminConfig(
        run=RunMode.SERVER, secret=SERVER_SECRET, notebook=NotebookMode.LOCAL
    )
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(config, database=scratch_db)
    assert "notebook = local runs the code of a cell as the user" in str(
        caught.value
    )
    assert caught.value.beanie_hint
