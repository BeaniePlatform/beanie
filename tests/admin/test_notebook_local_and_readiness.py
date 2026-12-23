"""Tests for Decision #1388: local notebook out-of-the-box execution, server/embedded
upfront readiness banner & disabled controls, and Notebook cell editor overlay alignment.
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode, NotebookMode, RunMode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    csrf_from_html,
    open_embedded_client,
    with_edit_log_in_database,
)
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
EMBEDDED_SECRET = "e" * 40
EMBEDDED_TOKEN = {"X-CSRF-Token": csrf_token(EMBEDDED_SECRET)}
PASSWORD = "a-very-long-test-password"
_REAL_PLAYWRIGHT_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path.home() / ".cache" / "ms-playwright"),
)


class Widget(Document):
    name: str
    qty: int = 1

    class Settings:
        name = "nb1388_widgets"


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    return with_edit_log_in_database(make_client)


@pytest.fixture
async def options(scratch_db: AsyncDatabase[Any]) -> dict[str, Any]:
    await init_on(scratch_db, Widget)
    return {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [Widget],
    }


# ------------------------------------------------ 1. Local mode out of the box


async def test_local_notebook_runs_out_of_the_box_without_notebook_uri(
    make_client: Callable[..., Any],
    options: dict[str, Any],
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> None:
    await Widget(name="alpha", qty=5).insert()
    config = AdminConfig(
        key=KEY,
        run=RunMode.LOCAL,
        notebook_folder=str(tmp_path),
    )
    client = await make_client(config, **options)

    opened = await client.get("/notebook")
    assert opened.status_code == 303
    book_url = opened.headers["location"]
    book_id = book_url.rsplit("/", 1)[-1]

    page = await client.get(book_url)
    assert page.status_code == 200
    assert "local MongoDB connection" in page.text

    ran = await client.post(
        f"/notebook/{book_id}/cells/c1/run",
        data={
            "code": "count = await Widget.find(Widget.name == 'alpha').count()\ncount + 41"
        },
        headers=TOKEN,
    )
    assert ran.status_code == 200
    assert "not safe" not in ran.text
    assert "not authenticated" not in ran.text
    assert '<pre class="nb-pre mono">42</pre>' in ran.text


# ------------------------------------ 2. Server & embedded upfront readiness


def _server_container_config(
    *, notebook_logins: dict[str, bool] | None = None
) -> AdminConfig:
    return AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
        notebook=NotebookMode.CONTAINER,
        notebook_image="own",
        notebook_runner=f"http://{LOCALHOST}:{closed_port()}",
        notebook_runner_token="r" * 40,
        notebook_gateway=f"{LOCALHOST}:{closed_port()}",
        notebook_gateway_token="g" * 40,
        notebook_logins=notebook_logins or {},
    )


async def _sign_in_server(
    client: Any, username: str, password: str
) -> dict[str, str]:
    reply = await client.post(
        "/login",
        data={"username": username, "password": password},
        headers={"X-CSRF-Token": login_csrf(SERVER_SECRET)},
    )
    assert reply.status_code == 303
    home = await client.get("/")
    return {"X-CSRF-Token": csrf_from_html(home.text)}


async def test_server_notebook_shows_setup_banner_and_disables_create_when_role_lacks_login(
    make_client: Callable[..., Any],
    options: dict[str, Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("boss", [ADMINISTRATOR.name], password=PASSWORD)

    client = await make_client(
        _server_container_config(notebook_logins={"analysts": False}),
        signed_in=False,
        **options,
    )
    headers = await _sign_in_server(client, "boss", PASSWORD)

    page = await client.get("/notebook")
    assert page.status_code == 200
    assert "nb-setup-callout" in page.text
    assert (
        f"beanie notebook login-plan --role {ADMINISTRATOR.name}" in page.text
    )
    assert "disabled" in page.text
    assert 'aria-disabled="true"' in page.text

    refused = await client.post("/notebook", headers=headers)
    assert refused.status_code == 303
    assert "flash=" in refused.headers["location"]
    assert (
        client.app.state.admin.notebooks.of(
            (await accounts.get_user("boss")).id
        )
        == []
    )


async def test_server_notebook_shows_setup_banner_and_disables_run_when_runner_lacks_role_login(
    make_client: Callable[..., Any],
    options: dict[str, Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    role = AccessRole(
        name="analysts",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="missing_ro",
    )
    await accounts.create_role(role)
    user = await accounts.create_user("ana", ["analysts"], password=PASSWORD)

    client = await make_client(
        _server_container_config(notebook_logins={"other_ro": False}),
        signed_in=False,
        **options,
    )
    headers = await _sign_in_server(client, "ana", PASSWORD)

    # Pre-existing stored notebook for ana so we can inspect /notebook/{id} too.
    books = client.app.state.admin.notebooks
    book = books.create(user.id, "Existing")
    await books.save(book)

    index = await client.get("/notebook")
    assert index.status_code == 200
    assert "nb-setup-callout" in index.text
    assert "missing_ro" in index.text
    assert "beanie notebook login-plan --role analysts" in index.text

    detail = await client.get(f"/notebook/{book.id}")
    assert detail.status_code == 200
    assert "nb-setup-callout" in detail.text
    assert 'id="run-all"' in detail.text
    assert "disabled" in detail.text

    run_reply = await client.post(
        f"/notebook/{book.id}/cells/c1/run",
        data={"code": "1 + 1"},
        headers=headers,
    )
    assert run_reply.status_code == 400
    assert "missing_ro" in run_reply.text


async def test_embedded_notebook_shows_setup_banner_when_role_lacks_login(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, Widget)

    def host_auth(_request: Any) -> Principal:
        return Principal(name="dana", user_id="dana", roles=(ADMINISTRATOR,))

    cfg = AdminConfig(
        run=RunMode.EMBEDDED,
        secret=EMBEDDED_SECRET,
        notebook=NotebookMode.CONTAINER,
        notebook_image="own",
        notebook_runner=f"http://{LOCALHOST}:{closed_port()}",
        notebook_runner_token="r" * 40,
        notebook_gateway=f"{LOCALHOST}:{closed_port()}",
        notebook_gateway_token="g" * 40,
    )
    async with open_embedded_client(
        scratch_db, config=cfg, auth=host_auth, models=[Widget]
    ) as client:
        page = await client.get("/notebook")
        assert page.status_code == 200
        assert "nb-setup-callout" in page.text
        assert (
            f"beanie notebook login-plan --role {ADMINISTRATOR.name}"
            in page.text
        )
        assert "disabled" in page.text

        refused = await client.post(
            "/notebook", headers={"X-CSRF-Token": csrf_from_html(page.text)}
        )
        assert refused.status_code == 303
        assert "flash=" in refused.headers["location"]


# -------------------------- 3. Real Playwright browser test (local + overlay)


async def test_browser_local_notebook_runs_and_editor_overlay_aligns_in_dark_mode(
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    await init_on(scratch_db, Widget)
    await Widget(name="alpha", qty=5).insert()

    key = secrets.token_hex(16)
    port = closed_port()
    base_url = f"http://{LOCALHOST}:{port}"
    app = create_admin_app(
        AdminConfig(
            run=RunMode.LOCAL,
            key=key,
            notebook_folder=str(tmp_path),
        ),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=[Widget],
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host=LOCALHOST, port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started

    console_errors: list[str] = []
    page_errors: list[str] = []
    try:
        async_playwright = pytest.importorskip(
            "playwright.async_api"
        ).async_playwright
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page(
                viewport={"width": 1280, "height": 900}
            )
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            await page.goto(f"{base_url}/notebook?key={key}")
            await page.wait_for_load_state("networkidle")

            # Switch to dark mode so we verify dark-mode token contrast & distinct colors.
            await page.evaluate(
                'document.documentElement.setAttribute("data-theme", "dark")'
            )

            cell = page.locator(".nb-cell").first
            ta = cell.locator("textarea.nb-code")
            pre = cell.locator("pre.nb-code-highlight")

            sample = (
                "from beanie import Document\n"
                'count = await Widget.find(Widget.name == "alpha").count()  # check\n'
                "count + 41"
            )
            await ta.fill(sample)

            pre_box = await pre.bounding_box()
            ta_box = await ta.bounding_box()
            assert pre_box is not None
            assert ta_box is not None
            assert abs(pre_box["y"] - ta_box["y"]) < 2, (pre_box, ta_box)
            assert abs(pre_box["height"] - ta_box["height"]) < 4, (
                pre_box,
                ta_box,
            )

            colors = await page.evaluate(
                """() => {
                    const pre = document.querySelector("pre.nb-code-highlight");
                    const pick = (sel) => {
                        const el = pre.querySelector(sel);
                        return el ? getComputedStyle(el).color : null;
                    };
                    return {
                        base: getComputedStyle(pre).color,
                        kw: pick(".syn-kw"),
                        str: pick(".syn-string"),
                        num: pick(".syn-int"),
                        fn: pick(".syn-fn"),
                        cls: pick(".syn-class"),
                        comment: pick(".syn-comment"),
                    };
                }"""
            )
            for kind in ("kw", "str", "num", "fn", "cls", "comment"):
                assert colors[kind] is not None, colors
                assert colors[kind] != colors["base"], (kind, colors)
            assert colors["kw"] != colors["str"], colors

            # Run the cell against real unauthenticated local MongoDB.
            await cell.locator('button:has-text("Run")').click()
            output = page.locator(".nb-cell .nb-pre").first
            await output.wait_for(state="visible", timeout=15_000)
            assert (await output.inner_text()).strip() == "42"

            # After htmx outerHTML swap, <pre> and <textarea> must STILL overlap 1-to-1.
            cell_after = page.locator(".nb-cell").first
            pre_after = await cell_after.locator(
                "pre.nb-code-highlight"
            ).bounding_box()
            ta_after = await cell_after.locator(
                "textarea.nb-code"
            ).bounding_box()
            assert pre_after is not None
            assert ta_after is not None
            assert abs(pre_after["y"] - ta_after["y"]) < 2, (
                pre_after,
                ta_after,
            )
            assert abs(pre_after["height"] - ta_after["height"]) < 4, (
                pre_after,
                ta_after,
            )

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=3)

    assert console_errors == []
    assert page_errors == []
