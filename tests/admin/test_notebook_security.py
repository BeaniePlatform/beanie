"""Feature tests for the local notebook security model: defaults, mode guards, login checks, and journaling."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import AdminSettingsError
from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig, NotebookMode, create_admin_app
from beanie.platform.admin._notebooks import child_env
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, SERVER_SECRET, with_edit_log_in_database
from tests.support.database import dsn_with_database, init_on, server_dsn

pytestmark = pytest.mark.feature


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """The panels of this module keep their edit log in the database."""
    return with_edit_log_in_database(make_client)


TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


class Pet(Document):
    name: str
    legs: int = 4

    class Settings:
        name = "pets"


@pytest.fixture
def login_uri(scratch_db: AsyncDatabase[Any]) -> str:
    return dsn_with_database(scratch_db.name)


@pytest.fixture
def on_config(login_uri: str) -> AdminConfig:
    return AdminConfig(
        key=KEY, notebook=NotebookMode.LOCAL, notebook_uri=login_uri
    )


@pytest.fixture
async def options(scratch_db: AsyncDatabase[Any]) -> dict[str, Any]:
    await init_on(scratch_db, Pet)
    return {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [Pet],
    }


async def test_the_notebook_is_local_with_a_login_and_off_by_word(
    make_client: Callable[..., Any],
    options: dict[str, Any],
    login_uri: str,
) -> None:
    client = await make_client(
        AdminConfig(key=KEY, notebook_uri=login_uri), **options
    )
    assert (await client.get("/notebook")).status_code == 303
    off = await make_client(
        AdminConfig(
            key=KEY, notebook=NotebookMode.OFF, notebook_uri=login_uri
        ),
        **options,
    )
    page = await off.get("/notebook")
    assert page.status_code == 403
    assert "The notebook is off" in page.text
    assert 'href="/notebook"' not in (await off.get("/")).text


async def test_an_explicit_setting_turns_it_on_locally(
    make_client: Callable[..., Any],
    on_config: AdminConfig,
    options: dict[str, Any],
) -> None:
    client = await make_client(on_config, **options)
    opened = await client.get("/notebook")
    assert opened.status_code == 303
    assert (await client.get(opened.headers["location"])).status_code == 200


def test_the_default_of_the_setting_is_none_not_on() -> None:
    assert AdminConfig().notebook is None


@pytest.mark.parametrize("run", [RunMode.SERVER, RunMode.EMBEDDED])
def test_a_shared_mode_refuses_the_local_notebook(
    scratch_db: AsyncDatabase[Any], run: RunMode, login_uri: str
) -> None:
    config = AdminConfig(
        run=run,
        secret=SERVER_SECRET,
        secure_cookies=True,
        notebook=NotebookMode.LOCAL,
        notebook_uri=login_uri,
    )
    with pytest.raises(
        AdminSettingsError, match="only for the local run mode"
    ) as caught:
        create_admin_app(config, database=scratch_db, uri=server_dsn())
    assert caught.value.beanie_hint


def test_the_notebook_off_in_the_server_mode_needs_nothing(
    scratch_db: AsyncDatabase[Any],
) -> None:
    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
        notebook=None,
    )
    app = create_admin_app(config, database=scratch_db, uri=server_dsn())
    assert app.state.admin.notebooks is None


def test_the_child_gets_the_login_of_the_notebook_not_the_panel(
    login_uri: str,
) -> None:
    env = child_env(login_uri, "shop", [])
    assert env["BEANIE_NOTEBOOK_DSN"] == login_uri


def test_the_local_notebook_uses_its_own_login_never_the_panel_uri(
    scratch_db: AsyncDatabase[Any], login_uri: str
) -> None:
    config = AdminConfig(
        key=KEY, notebook=NotebookMode.LOCAL, notebook_uri=login_uri
    )
    app = create_admin_app(config, database=scratch_db, uri=server_dsn())
    assert app.state.admin.notebooks._dsn == login_uri


def test_a_notebook_login_makes_a_notebook_without_a_panel_uri(
    scratch_db: AsyncDatabase[Any], on_config: AdminConfig
) -> None:
    app = create_admin_app(on_config, database=scratch_db)
    assert app.state.admin.notebooks is not None


def test_the_panel_uri_alone_makes_a_local_notebook(
    scratch_db: AsyncDatabase[Any],
) -> None:
    panel_uri = server_dsn()
    app = create_admin_app(
        AdminConfig(key=KEY), database=scratch_db, uri=panel_uri
    )
    assert app.state.admin.notebooks._dsn == panel_uri


def test_no_connection_at_all_makes_no_notebook_and_no_error(
    scratch_db: AsyncDatabase[Any],
) -> None:
    app = create_admin_app(AdminConfig(key=KEY), database=scratch_db)
    assert app.state.admin.notebooks is None
    assert "connection" in app.state.admin.notebook_off


async def test_a_run_that_cannot_be_journaled_does_not_start(
    make_client: Callable[..., Any],
    on_config: AdminConfig,
    options: dict[str, Any],
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    client = await make_client(on_config, **options)
    made = await client.post("/notebook", headers=TOKEN)
    notebook = made.headers["location"].rsplit("/", 1)[1]
    await client.get("/")
    await refuse_edit_log("notebook.run")
    ran = await client.post(
        f"/notebook/{notebook}/cells/c1/run",
        data={"code": "6 * 7"},
        headers=TOKEN,
    )
    assert "edit log" in ran.text or "journal" in ran.text.lower()
    assert '<pre class="nb-pre mono">42</pre>' not in ran.text


async def test_the_page_says_it_is_code_execution_with_the_rights_of_the_panel(
    make_client: Callable[..., Any],
    on_config: AdminConfig,
    options: dict[str, Any],
) -> None:
    client = await make_client(on_config, **options)
    opened = await client.get("/notebook")
    page = await client.get(opened.headers["location"])
    assert "This is code execution with the rights of the panel" in page.text
    index = await client.get("/notebook")
    assert "This is code execution with the rights of the panel" in index.text


async def test_an_unauthenticated_login_closes_the_notebook(
    make_client: Callable[..., Any],
    on_config: AdminConfig,
    options: dict[str, Any],
) -> None:
    client = await make_client(on_config, **options)
    made = await client.post("/notebook", headers=TOKEN)
    notebook = made.headers["location"].rsplit("/", 1)[1]
    ran = await client.post(
        f"/notebook/{notebook}/cells/c1/run",
        data={"code": "6 * 7"},
        headers=TOKEN,
    )
    assert "not safe" in ran.text
    assert "not authenticated" in ran.text
    assert '<pre class="nb-pre mono">42</pre>' not in ran.text
