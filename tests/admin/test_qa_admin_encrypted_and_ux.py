"""Regression tests for BT-332: encrypted inline edit, notebook keys, standalone lifespan, markdown, and analysis."""

from __future__ import annotations

import base64
import importlib
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.auth.csrf import csrf_token
from beanie.fields import AesGcm256, AesSiv, Encrypted, Keys, Sensitive
from beanie.platform.admin import AdminConfig, ModelAdmin, create_admin_app
from beanie.platform.admin._notebooks import Notebooks
from tests.support.database import dsn_with_database, init_on
from tests.support.notebook_runner import (
    fine_login,
    remove_sys_path,
    with_sys_path,
    write_importable_module,
)
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

KEY = "bt-332-test-key"

ENCRYPTED_NB_MODULE = (
    "from typing import Annotated\n"
    "from beanie import Document\n"
    "from beanie.fields import AesSiv, Encrypted\n"
    "\n"
    "class NbCustomer(Document):\n"
    "    name: str\n"
    "    tax_id: Annotated[str, Encrypted(AesSiv())]\n"
    "\n"
    "    class Settings:\n"
    '        name = "nb_customers"\n'
    "\n"
    "class NbOrder(Document):\n"
    "    number: str\n"
    "    total: float\n"
    "\n"
    "    class Settings:\n"
    '        name = "nb_orders"\n'
)


class QaCustomerSiv(Document):
    name: str
    tier: str
    email: Sensitive[str]
    tax_id: Annotated[str, Encrypted(AesSiv())]

    class Settings:
        name = "qa_customers_siv"


class QaCustomerGcm(Document):
    name: str
    tier: str
    ssn: Annotated[str, Encrypted(AesGcm256())]

    class Settings:
        name = "qa_customers_gcm"


class QaOrder(Document):
    number: str
    region: str
    total: float

    class Settings:
        name = "qa_orders"


class QaStandaloneItem(Document):
    sku: str
    title: str

    class Settings:
        name = "qa_standalone_items"


class QaStandaloneAdmin(ModelAdmin):
    list_display = ("sku", "title")


@pytest.fixture
def encrypted_nb_module(tmp_path: Path) -> Iterator[str]:
    name = "nb_bt332_encrypted_models"
    write_importable_module(tmp_path, name, ENCRYPTED_NB_MODULE)
    added = with_sys_path(tmp_path)
    try:
        yield name
    finally:
        remove_sys_path(added, [name])


# ---------------------------------------------------------------------- P0 #1


async def test_inline_edit_unrelated_field_on_encrypted_siv_and_gcm_models(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    keys = Keys(root=Sensitive(secrets.token_bytes(32)))
    await init_on(
        scratch_db,
        QaCustomerSiv,
        QaCustomerGcm,
        keys=keys,
        skip_indexes=True,
        skip_search_indexes=True,
    )

    alice = QaCustomerSiv(
        name="Alice",
        tier="enterprise",
        email=Sensitive("alice@example.com"),
        tax_id="US-99-1234567",
    )
    await alice.insert()
    bob = QaCustomerGcm(
        name="Bob",
        tier="standard",
        ssn="123-45-6789",
    )
    await bob.insert()

    raw_alice_before = await scratch_db["qa_customers_siv"].find_one(
        {"_id": alice.id}
    )
    raw_bob_before = await scratch_db["qa_customers_gcm"].find_one(
        {"_id": bob.id}
    )
    assert raw_alice_before is not None
    assert raw_bob_before is not None
    cipher_siv_before = raw_alice_before["tax_id"]
    cipher_gcm_before = raw_bob_before["ssn"]

    client = await make_client(models=[QaCustomerSiv, QaCustomerGcm])
    csrf = {"X-CSRF-Token": csrf_token(client.app.state.start_key)}

    res_siv = await client.post(
        "/c/qa_customers_siv/inline",
        headers=csrf,
        json={
            "documents": [
                {
                    "id": str(alice.id),
                    "fields": [
                        {
                            "name": "tier",
                            "old": "enterprise",
                            "new": "vip",
                            "old_null": False,
                            "null": False,
                        }
                    ],
                }
            ]
        },
    )
    assert res_siv.status_code == 200
    body_siv = res_siv.json()["results"][0]
    assert body_siv["status"] == "saved", body_siv

    res_gcm = await client.post(
        "/c/qa_customers_gcm/inline",
        headers=csrf,
        json={
            "documents": [
                {
                    "id": str(bob.id),
                    "fields": [
                        {
                            "name": "tier",
                            "old": "standard",
                            "new": "pro",
                            "old_null": False,
                            "null": False,
                        }
                    ],
                }
            ]
        },
    )
    assert res_gcm.status_code == 200
    body_gcm = res_gcm.json()["results"][0]
    assert body_gcm["status"] == "saved", body_gcm

    raw_alice_after = await scratch_db["qa_customers_siv"].find_one(
        {"_id": alice.id}
    )
    raw_bob_after = await scratch_db["qa_customers_gcm"].find_one(
        {"_id": bob.id}
    )
    assert raw_alice_after is not None
    assert raw_bob_after is not None
    assert raw_alice_after["tier"] == "vip"
    assert raw_alice_after["tax_id"] == cipher_siv_before
    assert raw_bob_after["tier"] == "pro"
    assert raw_bob_after["ssn"] == cipher_gcm_before

    reloaded_alice = await QaCustomerSiv.get(alice.id)
    reloaded_bob = await QaCustomerGcm.get(bob.id)
    assert reloaded_alice is not None
    assert reloaded_alice.tier == "vip"
    assert reloaded_alice.tax_id == "US-99-1234567"
    assert reloaded_bob is not None
    assert reloaded_bob.tier == "pro"
    assert reloaded_bob.ssn == "123-45-6789"


# ---------------------------------------------------------------------- P0 #2


async def test_local_notebook_works_with_encrypted_models_from_env_and_init_beanie(
    scratch_db: AsyncDatabase[Any],
    encrypted_nb_module: str,
    monkeypatch: Any,
) -> None:
    raw_secret = secrets.token_bytes(32)
    b64_secret = base64.b64encode(raw_secret).decode("ascii")
    mod = importlib.import_module(encrypted_nb_module)
    nb_customer_cls = mod.NbCustomer
    nb_order_cls = mod.NbOrder

    await init_on(
        scratch_db,
        nb_customer_cls,
        nb_order_cls,
        keys=Keys(root=Sensitive(raw_secret)),
        skip_indexes=True,
        skip_search_indexes=True,
    )
    await nb_customer_cls(name="Carol", tax_id="EU-11-2222").insert()
    await nb_order_cls(number="ORD-1", total=125.0).insert()

    # Case A: BEANIE_KEYS is in the environment
    monkeypatch.setenv("BEANIE_KEYS", b64_secret)
    dsn = dsn_with_database(scratch_db.name)
    books_env = Notebooks(
        dsn,
        scratch_db.name,
        [encrypted_nb_module],
        login_check=fine_login,
    )
    try:
        nb = books_env.create("me")
        c1 = nb.cells[0]
        nb.set_code(c1.id, "await NbOrder.find_all().count()")
        ran_order = await nb.run(c1.id)
        assert ran_order.status == "ok", ran_order.error
        assert any(out.get("text") == "1" for out in ran_order.outputs), (
            ran_order.outputs
        )

        c2 = nb.add_cell()
        nb.set_code(
            c2.id,
            "import os; (await NbCustomer.find_all().count(), 'BEANIE_KEYS' in os.environ)",
        )
        ran_cust = await nb.run(c2.id)
        assert ran_cust.status == "ok", ran_cust.error
        assert any(
            "(1, False)" in str(out.get("text", ""))
            for out in ran_cust.outputs
        ), ran_cust.outputs
    finally:
        await books_env.close()

    # Case B: BEANIE_KEYS NOT in env, but init_beanie(keys=...) was called on the models
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    app = create_admin_app(
        AdminConfig(key=KEY),
        uri=dsn,
        models=[nb_customer_cls, nb_order_cls],
    )
    async with app.router.lifespan_context(app):
        panel_books = app.state.admin.notebooks
        assert panel_books is not None
        nb2 = panel_books.create("me")
        c3 = nb2.cells[0]
        nb2.set_code(c3.id, "await NbOrder.find_all().count()")
        ran2 = await nb2.run(c3.id)
        assert ran2.status == "ok", ran2.error
        assert any(out.get("text") == "1" for out in ran2.outputs), (
            ran2.outputs
        )


# ---------------------------------------------------------------------- P0 #3


async def test_standalone_create_admin_app_initializes_models_in_lifespan(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["qa_standalone_items"].insert_one(
        {"sku": "SKU-01", "title": "Widget"}
    )
    dsn = dsn_with_database(scratch_db.name)
    app = create_admin_app(
        AdminConfig(key=KEY),
        uri=dsn,
        models=[QaStandaloneItem],
        registry={QaStandaloneItem: QaStandaloneAdmin},
    )
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url=f"http://{LOCALHOST}"
        ) as http:
            ready = await http.get("/ready")
            assert ready.status_code == 200
            assert ready.json()["status"] == "ok"

            login = await http.get(f"/?key={KEY}", follow_redirects=True)
            assert login.status_code == 200

            page = await http.get("/c/qa_standalone_items")
            assert page.status_code == 200
            assert "SKU-01" in page.text
            assert "Widget" in page.text

    # Re-entering lifespan when models are already initialized stays idempotent.
    app2 = create_admin_app(
        AdminConfig(key=KEY),
        uri=dsn,
        models=[QaStandaloneItem],
        registry={QaStandaloneItem: QaStandaloneAdmin},
    )
    async with app2.router.lifespan_context(app2):
        transport2 = httpx2.ASGITransport(app=app2)
        async with httpx2.AsyncClient(
            transport=transport2, base_url=f"http://{LOCALHOST}"
        ) as http2:
            ready2 = await http2.get("/ready")
            assert ready2.status_code == 200
            assert ready2.json()["status"] == "ok"


# ---------------------------------------------------------------------- P1 #5


def test_assistant_markdown_renders_formatting_safely_and_escapes_xss() -> (
    None
):
    from beanie.platform.admin._markdown import render_markdown

    sample = (
        "Here is **bold** and `inline_code` with <script>alert(1)</script>.\n\n"
        "- First **item**\n"
        "- Second `item` <img src=x onerror=alert(1)>\n\n"
        "```python\n"
        "x = 1 < 2\n"
        "```\n\n"
        "| Region | Revenue |\n"
        "| --- | --- |\n"
        "| NA | **4700** |\n"
        "| EU | `2870` |\n"
    )
    rendered = str(render_markdown(sample))

    assert "<strong>bold</strong>" in rendered
    assert "<code>inline_code</code>" in rendered
    assert "<script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "<img " not in rendered
    assert "&lt;img src=x onerror=alert(1)&gt;" in rendered
    assert "<ul" in rendered
    assert "<li>First <strong>item</strong></li>" in rendered
    assert "<pre" in rendered
    assert "<code>x = 1 &lt; 2</code>" in rendered
    assert "<table" in rendered
    assert "<th>Region</th>" in rendered
    assert "<td><strong>4700</strong></td>" in rendered
    assert "<td><code>2870</code></td>" in rendered


async def test_chat_template_renders_assistant_markdown_and_escapes_script(
    scratch_db: AsyncDatabase[Any],
) -> None:
    from starlette.requests import Request

    from beanie._modes import RunMode
    from beanie.platform.admin._app import (
        PageRenderer,
        _make_authenticator,
        _make_state,
    )

    config = AdminConfig(key=KEY)
    state = _make_state(config, None, scratch_db, None, None, None, (), None)
    auth = _make_authenticator(state, config, RunMode.LOCAL, None)
    renderer = PageRenderer(state, config, auth, RunMode.LOCAL)

    scope: dict[str, Any] = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/assistant/panel",
        "raw_path": b"/assistant/panel",
        "query_string": b"",
        "headers": [],
        "root_path": "",
    }
    request = Request(scope)
    response = await renderer(
        request,
        "_chat.html",
        fragment=True,
        providers=["openai"],
        keyless=set(),
        chat={
            "id": "c1",
            "provider": "openai",
            "model": "gpt-test",
            "mode": "read",
        },
        chats=[],
        where="in memory",
        keeps="1 hour",
        problem=None,
        needs_key=False,
        keys_url="/keys",
        pending=None,
        can_approve=False,
        chat_why="",
        max_prompt=1000,
        modes=[],
        mode_notes={"read": "Read only."},
        turns=[
            {
                "role": "user",
                "text": "Show **raw** <script>bad()</script>",
                "runs": [],
                "actions": [],
                "usage": "",
            },
            {
                "role": "assistant",
                "text": "Total is **4700** (`NA`) <script>alert(1)</script>",
                "runs": [],
                "actions": [],
                "usage": "",
            },
        ],
    )
    html = bytes(response.body).decode("utf-8")
    assert "<strong>4700</strong>" in html
    assert "<code>NA</code>" in html
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    # User turns stay plain escaped text, not rendered as Markdown
    assert "Show **raw** &lt;script&gt;bad()&lt;/script&gt;" in html


# ---------------------------------------------------------------------- P1 #6


async def test_analysis_group_invalid_agg_syntax_shows_visible_error_banner(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    await init_on(
        scratch_db,
        QaOrder,
        skip_indexes=True,
        skip_search_indexes=True,
    )
    await QaOrder(number="ORD-1", region="NA", total=100.0).insert()
    client = await make_client(models=[QaOrder])

    # Missing `name=` entirely: `a2=total`
    res1 = await client.get(
        "/c/qa_orders/analysis?add=group&a1=region&a2=total"
    )
    assert res1.status_code == 200
    import re

    notices1 = re.findall(
        r'<div class="notice notice-danger" role="alert">(.*?)</div>',
        res1.text,
        re.DOTALL,
    )
    assert notices1, "expected a visible danger notice banner"
    assert "invalid aggregation" in notices1[0]
    assert "name=function:field" in notices1[0]
    assert '<details class="step-add" open>' in res1.text
    assert 'name="a2" value="total"' in res1.text

    # Invalid function name: `a2=a2=total`
    res2 = await client.get(
        "/c/qa_orders/analysis?add=group&a1=region&a2=a2=total"
    )
    assert res2.status_code == 200
    notices2 = re.findall(
        r'<div class="notice notice-danger" role="alert">(.*?)</div>',
        res2.text,
        re.DOTALL,
    )
    assert notices2, "expected a visible danger notice banner"
    assert "unknown function" in notices2[0]
    assert "name=function:field" in notices2[0]
