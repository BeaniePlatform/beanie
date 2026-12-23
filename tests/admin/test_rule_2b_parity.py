"""Feature tests for Rule 2b parity across Admin, MCP, and CLI."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import AsyncExitStack
from html.parser import HTMLParser
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner
from pymongo import AsyncMongoClient, MongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.database import Database

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError
from beanie.executors.cli import cli
from beanie.platform.access import (
    AccessRole,
    Collections,
    RunMode,
)
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import ActionContext, AdminConfig, ModelAdmin
from beanie.platform.admin._sessions import login_csrf
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import open_session
from tests.support.admin import KEY, SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.database import init_on, server_dsn, unique_database_name
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
SERVER_CONFIG = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=False,
    assistant=True,
)
SERVICE_COLLECTION = "_beanie_admin"


class Customer(Document):
    """Customer record for parity tests."""

    name: str
    country: str = "US"

    class Settings:
        name = "customers"


class Order(Document):
    """Order record for parity tests."""

    sku: str
    total: int = 10

    class Settings:
        name = "orders"


class Payment(Document):
    """Payment record for parity tests."""

    reference: str
    amount: int = 10

    class Settings:
        name = "payments"


class ArchiveLog(Document):
    """Intentionally uninitialized model for CLI --models catalogue tests."""

    note: str = ""

    class Settings:
        name = "archive_logs"


def mark_vip(context: ActionContext) -> str:
    """Sample bulk action for action-refusal parity tests."""
    return f"marked {len(context.ids)}"


class CustomerAdmin(ModelAdmin):
    actions = [mark_vip]


class _HiddenInputs(HTMLParser):
    """Extract hidden input name/value pairs from an HTML form."""

    def __init__(self) -> None:
        super().__init__()
        self.values: dict[str, str] = {}

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag != "input":
            return
        mapping = dict(attrs)
        name = mapping.get("name")
        if mapping.get("type") == "hidden" and name:
            self.values[name] = mapping.get("value") or ""


def _hidden_inputs(html: str) -> dict[str, str]:
    parser = _HiddenInputs()
    parser.feed(html)
    return parser.values


@pytest.fixture
def admin_models() -> Sequence[type[Document]]:
    return (Customer, Order, Payment)


@pytest.fixture
async def seeded_accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    """Accounts and sample documents shared by server parity tests."""
    await init_on(scratch_db, Customer, Order, Payment)
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset(
            {
                Right.READ,
                Right.QUERY,
                Right.EXPORT,
                Right.HISTORY,
                Right.ASSISTANT,
            }
        ),
    )
    orders_editor = AccessRole(
        name="ordersedit",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights=frozenset({Right.READ, Right.CREATE, Right.EDIT}),
    )
    strict_reader = AccessRole(
        name="strict_reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    await accounts.create_role(viewer)
    await accounts.create_role(orders_editor)
    await accounts.create_role(strict_reader)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user(
        "fay", [viewer.name, orders_editor.name], password=PASSWORD
    )
    await accounts.create_user("sam", [strict_reader.name], password=PASSWORD)
    await accounts.create_user("bob", [viewer.name], password=PASSWORD)
    await scratch_db["customers"].insert_one({"name": "c0", "country": "US"})
    await scratch_db["orders"].insert_one({"sku": "a1", "total": 25})
    await scratch_db["payments"].insert_one({"reference": "p1", "amount": 25})
    return accounts


@pytest.fixture
async def server(
    make_client: Callable[..., Any], seeded_accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start(**options: Any) -> AdminClient:
            if not first:
                options.setdefault("registry", {Customer: CustomerAdmin})
                first.append(
                    await make_client(
                        SERVER_CONFIG, signed_in=False, **options
                    )
                )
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


async def _logged_in(server: Callable[..., Any], name: str) -> AdminClient:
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


@pytest.fixture
def sync_db() -> Iterator[Database[Any]]:
    """Synchronous unique database for CLI tests invoking asyncio.run."""
    client: MongoClient[Any] = MongoClient(server_dsn())
    name = unique_database_name("admin_cli")
    client.drop_database(name)
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


# --------------------------------------------------------------------- U2-021


async def test_accounts_create_role_refuses_existing_without_replace(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """Accounts.create_role refuses a taken name unless replace=True, and internal updates still work."""
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    original = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY, Right.EXPORT}),
    )
    await accounts.create_role(original)

    replacement = AccessRole(
        name="viewer",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.NOTEBOOK}),
        notebook_login="analysts",
    )
    with pytest.raises(AccessError) as caught:
        await accounts.create_role(replacement)
    assert caught.value.message == "the role viewer already exists"
    assert caught.value.beanie_hint is not None
    assert "replace" in caught.value.beanie_hint.lower()

    kept = await accounts.get_role("viewer")
    assert isinstance(kept, AccessRole)
    assert kept.mode is Mode.READ_ONLY
    assert kept.rights == frozenset({Right.READ, Right.QUERY, Right.EXPORT})

    # replace=True updates an existing role
    await accounts.create_role(replacement, replace=True)
    updated = await accounts.get_role("viewer")
    assert isinstance(updated, AccessRole)
    assert updated.mode is Mode.FULL
    assert updated.rights == frozenset({Right.READ, Right.NOTEBOOK})

    # replace=True also creates a brand-new role
    fresh = AccessRole(
        name="fresh_role",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ}),
    )
    await accounts.create_role(fresh, replace=True)
    assert (await accounts.get_role("fresh_role")).name == "fresh_role"

    # Internal updates on existing roles continue to succeed
    await accounts.set_role_for_tokens("viewer", True)
    await accounts.set_role_notebook_login("viewer", "ops")
    after_internal = await accounts.get_role("viewer")
    assert isinstance(after_internal, AccessRole)
    assert after_internal.for_tokens is True
    assert after_internal.notebook_login == "ops"


async def test_admin_new_role_form_refuses_taken_name_while_change_replaces(
    server: Callable[..., Any], seeded_accounts: Accounts
) -> None:
    """New role form refuses a taken name without CLI flags; Change role page replaces it."""
    root = await _logged_in(server, "root")

    new_page = await root.get("/admin/roles/new")
    assert new_page.status_code == 200
    new_hidden = _hidden_inputs(new_page.text)

    edit_page = await root.get("/admin/roles/new?role=viewer")
    assert edit_page.status_code == 200
    edit_hidden = _hidden_inputs(edit_page.text)

    base_fields: dict[str, Any] = {
        "name": "viewer",
        "mode": "full",
        "collections": "all",
        "all": ["READ"],
    }

    # Submitting the New role form with an existing name is refused
    refused = await root.post(
        "/admin/roles/add",
        data={**new_hidden, **base_fields},
    )
    assert refused.status_code == 400
    assert "the role viewer already exists" in refused.text
    assert "--replace" not in refused.text
    assert "Change" in refused.text
    untouched = await seeded_accounts.get_role("viewer")
    assert isinstance(untouched, AccessRole)
    assert untouched.mode is Mode.READ_ONLY
    assert Right.EXPORT in untouched.rights

    # Validation error on Change role preserves replace state for re-submission
    bad_edit = await root.post(
        "/admin/roles/add",
        data={
            **edit_hidden,
            "name": "viewer",
            "mode": "full",
            "collections": "selected",
            "select_names": "",
            "all": ["READ"],
        },
    )
    assert bad_edit.status_code == 400
    retry_hidden = _hidden_inputs(bad_edit.text)

    # Submitting the corrected Change role form replaces the existing role
    replaced = await root.post(
        "/admin/roles/add",
        data={**retry_hidden, **base_fields},
    )
    assert replaced.status_code == 303
    location = replaced.headers.get("location", "")
    assert "/admin/roles" in location
    assert "flash=created" not in location
    changed = await seeded_accounts.get_role("viewer")
    assert isinstance(changed, AccessRole)
    assert changed.mode is Mode.FULL
    assert changed.rights == frozenset({Right.READ})


# --------------------------------------------------------------------- U2-025


async def test_policy_matchers_warn_at_start_in_admin_and_mcp_and_explain_empty_views(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unmatched select/exclude policy matchers warn in both Admin and MCP and explain empty home/404."""
    await init_on(scratch_db, Customer, Order, Payment)
    await scratch_db["customers"].insert_one({"name": "c0"})
    await scratch_db["orders"].insert_one({"sku": "a1"})
    await scratch_db["payments"].insert_one({"reference": "p1"})

    # 1. Admin startup warnings + true cause on empty home and 404
    bad_admin = AdminConfig(
        run=RunMode.LOCAL,
        key=KEY,
        collections={"ghost_table": CollectionRules()},
        select_names=("ordres",),
        exclude_names=("paymnets",),
        select_prefixes=("ghost_",),
        exclude_prefixes=("nope_",),
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        client = await make_client(bad_admin)
        home = await client.get("/")
        hidden = await client.get("/c/orders")
        unmodeled = await client.get("/c/nosuch")

    admin_warnings = [record.getMessage() for record in caplog.records]
    for token in ("ordres", "paymnets", "ghost_", "nope_"):
        assert any(
            token in msg and "matches no collection" in msg
            for msg in admin_warnings
        ), f"missing unmatched warning for {token!r} in {admin_warnings}"

    assert home.status_code == 200
    assert "This database has no collections yet." not in home.text
    assert "policy" in home.text.lower()
    assert "ordres" in home.text

    assert hidden.status_code == 404
    assert "A collection is shown only with a model" not in hidden.text
    assert "not available under this policy" in hidden.text.lower()

    # Negative control: unmodeled collection still reports missing model
    assert unmodeled.status_code == 404
    assert "A collection is shown only with a model" in unmodeled.text

    # 2. MCP startup warnings (Rule 2b parity)
    caplog.clear()
    bad_mcp = McpConfig(
        run=RunMode.LOCAL,
        select_names=("ordres",),
        exclude_names=("paymnets",),
        select_prefixes=("ghost_",),
        exclude_prefixes=("nope_",),
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        async with open_session(
            server_dsn(),
            scratch_db.name,
            bad_mcp,
            models=(Customer, Order, Payment),
        ):
            pass

    mcp_warnings = [record.getMessage() for record in caplog.records]
    for token in ("ordres", "paymnets", "ghost_", "nope_"):
        assert any(
            token in msg and "matches no collection" in msg
            for msg in mcp_warnings
        ), f"missing MCP unmatched warning for {token!r} in {mcp_warnings}"

    # 3. Negative control: matching policy matchers emit NO unmatched warnings in Admin or MCP
    caplog.clear()
    good_admin = AdminConfig(
        run=RunMode.LOCAL,
        key=KEY,
        select_names=("orders",),
        select_prefixes=("cust",),
        exclude_names=("payments",),
        exclude_prefixes=("pay",),
    )
    good_mcp = McpConfig(
        run=RunMode.LOCAL,
        select_names=("orders",),
        select_prefixes=("cust",),
        exclude_names=("payments",),
        exclude_prefixes=("pay",),
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        await make_client(good_admin)
        async with open_session(
            server_dsn(),
            scratch_db.name,
            good_mcp,
            models=(Customer, Order, Payment),
        ):
            pass
    assert not any(
        "matches no collection" in record.getMessage()
        for record in caplog.records
    )

    # 4. Exclude-only policy hiding all modeled collections explains policy on home
    exclude_all = AdminConfig(
        run=RunMode.LOCAL,
        key=KEY,
        exclude_names=("customers", "orders", "payments"),
    )
    excluded_client = await make_client(exclude_all)
    excluded_home = await excluded_client.get("/")
    assert excluded_home.status_code == 200
    assert "This database has no collections yet." not in excluded_home.text
    assert "policy" in excluded_home.text.lower()


async def test_empty_home_without_policy_filters_still_says_no_collections_yet(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    """Negative control: an admin with no policy filters keeps the empty message."""
    client = await make_client(
        AdminConfig(run=RunMode.LOCAL, key=KEY), models=()
    )
    home = await client.get("/")
    assert home.status_code == 200
    assert "This database has no collections yet." in home.text

    # Models present, no policy filters, all models hidden from view -> still empty message
    await init_on(scratch_db, Customer)

    class HiddenCustomerAdmin(ModelAdmin):
        hidden = True

    hidden_client = await make_client(
        AdminConfig(run=RunMode.LOCAL, key=KEY),
        models=(Customer,),
        registry={Customer: HiddenCustomerAdmin},
    )
    hidden_home = await hidden_client.get("/")
    assert hidden_home.status_code == 200
    assert "This database has no collections yet." in hidden_home.text


def test_cli_role_and_token_create_warn_on_unmatched_matchers(
    sync_db: Database[Any],
) -> None:
    """CLI role create and token create warn on unmatched select/exclude matchers and stay quiet on matches."""
    dsn = server_dsn()
    db_name = sync_db.name
    sync_db["orders"].insert_one({"sku": "a1", "total": 25})

    async def seed_user() -> None:
        client: AsyncMongoClient[Any] = AsyncMongoClient(dsn)
        try:
            accounts = Accounts(client[db_name])
            await accounts._start(indexes=True)
            viewer = AccessRole(
                name="viewer",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights=frozenset({Right.READ, Right.QUERY}),
            )
            await accounts.create_role(viewer)
            await accounts.create_user("bob", [viewer.name], password=PASSWORD)
        finally:
            await client.close()

    asyncio.run(seed_user())

    role_result = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "role",
            "create",
            "gtypo",
            "--preset",
            "viewer",
            "--collections",
            "selected",
            "--select-name",
            "nosuch",
            "--select-prefix",
            "miss_",
            "--exclude-name",
            "badex",
            "--exclude-prefix",
            "ghost_",
        ],
    )
    assert role_result.exit_code == 0, role_result.output
    for token in ("nosuch", "miss_", "badex", "ghost_"):
        assert token in role_result.output
    assert "matches no collection" in role_result.output

    # Negative control: matching matcher (including uninitialized --models) emits no unmatched warning
    role_ok = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "role",
            "create",
            "gvalid",
            "--preset",
            "viewer",
            "--models",
            __name__,
            "--collections",
            "selected",
            "--select-name",
            "archive_logs",
        ],
    )
    assert role_ok.exit_code == 0, role_ok.output
    assert "matches no collection" not in role_ok.output

    role_all = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "role",
            "create",
            "gall",
            "--preset",
            "viewer",
        ],
    )
    assert role_all.exit_code == 0, role_all.output
    assert "matches no collection" not in role_all.output

    token_result = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "token",
            "create",
            "bob",
            "--name",
            "typo",
            "--select-name",
            "nosuch",
            "--select-prefix",
            "miss_",
        ],
    )
    assert token_result.exit_code == 0, token_result.output
    assert "nosuch" in token_result.output
    assert "miss_" in token_result.output
    assert "matches no collection" in token_result.output

    token_ok = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "token",
            "create",
            "bob",
            "--name",
            "valid",
            "--select-name",
            "orders",
        ],
    )
    assert token_ok.exit_code == 0, token_ok.output
    assert "matches no collection" not in token_ok.output

    token_all = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "token",
            "create",
            "bob",
            "--name",
            "unrestricted",
        ],
    )
    assert token_all.exit_code == 0, token_all.output
    assert "matches no collection" not in token_all.output


# --------------------------------------------------------------------- U2-040


def test_history_retain_rejects_unknown_collection_against_models(
    sync_db: Database[Any],
) -> None:
    """history retain --collection stops loudly before modifying anything when a name is not in --models."""
    journal = sync_db[journal_collection(SERVICE_COLLECTION)]
    inserted = journal.insert_one(
        {
            "security": False,
            "action": "edit",
            "collection": "orders",
            "at": dt.datetime.now(dt.UTC) - dt.timedelta(days=1),
        }
    )
    dsn = server_dsn()
    db_name = sync_db.name

    bad = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "--models",
            __name__,
            "history",
            "retain",
            "--ttl",
            "P90D",
            "--collection",
            "nosuch",
            "--dry-run",
        ],
    )
    assert bad.exit_code != 0
    assert "there is no collection 'nosuch'" in bad.output
    for known in ("archive_logs", "customers", "orders", "payments"):
        assert known in bad.output

    bad_ttl = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "history",
            "retain",
            "--ttl",
            "not-a-ttl",
        ],
    )
    assert bad_ttl.exit_code != 0
    assert "not-a-ttl" in bad_ttl.output

    # Mixed repeatable flags with --yes must fail before stamping any entry
    mixed = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "--models",
            __name__,
            "history",
            "retain",
            "--ttl",
            "P90D",
            "--collection",
            "orders",
            "--collection",
            "nosuch",
            "--yes",
        ],
    )
    assert mixed.exit_code != 0
    assert "there is no collection 'nosuch'" in mixed.output
    stored = journal.find_one({"_id": inserted.inserted_id})
    assert stored is not None
    assert "expires_at" not in stored

    good = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "--models",
            __name__,
            "history",
            "retain",
            "--ttl",
            "P90D",
            "--collection",
            "orders",
            "--dry-run",
        ],
    )
    assert good.exit_code == 0, good.output
    assert "matched: 1" in good.output

    all_entries = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            "history",
            "retain",
            "--ttl",
            "P90D",
            "--dry-run",
        ],
    )
    assert all_entries.exit_code == 0, all_entries.output
    assert "matched: 1" in all_entries.output


# ------------------------------------------------------------ U2-017 & U2-038


def _assert_policy_refusal(
    text: str, right_label: str, collection: str, expected_held: Sequence[str]
) -> None:
    assert f"{right_label} is not among the rights you hold on" in text
    assert collection in text
    assert "Your rights here:" in text
    for label in expected_held:
        assert label in text
    assert "Ask for the missing right." in text
    assert "Your mode or your database user does not allow" not in text


async def test_admin_write_refusals_use_policy_error_wording(
    server: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    """Every admin write refusal renders PolicyError message + hint matching MCP."""
    doc = await scratch_db["customers"].find_one({"name": "c0"})
    assert doc is not None
    doc_id = str(doc["_id"])
    fay = await _logged_in(server, "fay")
    held = ("Export", "History", "Query", "View")

    # 1. GET /c/customers/new (Add)
    new_doc = await fay.get("/c/customers/new")
    assert new_doc.status_code == 403
    _assert_policy_refusal(new_doc.text, "Add", "customers", held)

    # 2. POST /c/customers/inline (Change JSON)
    inline = await fay.post("/c/customers/inline", json={"documents": []})
    assert inline.status_code == 403
    _assert_policy_refusal(inline.json()["error"], "Change", "customers", held)

    # 3. POST /c/customers/new/save (Add POST HTML)
    saved = await fay.post(
        "/c/customers/new/save", data={"name": "c1", "country": "FR"}
    )
    assert saved.status_code == 403
    _assert_policy_refusal(saved.text, "Add", "customers", held)

    # 4. POST /c/customers/d/<id>/delete (Delete HTML)
    deleted = await fay.post(f"/c/customers/d/{doc_id}/delete")
    assert deleted.status_code == 403
    _assert_policy_refusal(deleted.text, "Delete", "customers", held)

    # 5. POST /c/customers/d/<id>/restore with HX-Request: true (HTMX toast refusal)
    restored = await fay.post(
        f"/c/customers/d/{doc_id}/restore",
        headers={"HX-Request": "true"},
    )
    assert restored.status_code == 403
    trigger = restored.headers.get("hx-trigger", "")
    _assert_policy_refusal(trigger, "Delete", "customers", held)

    # 6. POST /c/customers/action (Bulk action Change refusal + positive control)
    action = await fay.post(
        "/c/customers/action",
        data={"action": "mark_vip", "id": [doc_id]},
    )
    assert action.status_code == 403
    _assert_policy_refusal(action.text, "Change", "customers", held)

    root = await _logged_in(server, "root")
    allowed_action = await root.post(
        "/c/customers/action",
        data={"action": "mark_vip", "id": [doc_id]},
    )
    assert allowed_action.status_code == 200


async def test_admin_export_and_assistant_refusals_use_policy_error_wording(
    server: Callable[..., Any],
) -> None:
    """Export and assistant refusals render PolicyError text + hint on the error page, with positive controls."""
    sam = await _logged_in(server, "sam")

    exported = await sam.get("/c/customers/export?format=csv")
    assert exported.status_code == 403
    assert "text/html" in exported.headers.get("content-type", "")
    _assert_policy_refusal(
        exported.text, "Export", "customers", ("Query", "View")
    )
    assert "your role may not export this collection" not in exported.text

    keys_page = await sam.get("/keys")
    assert keys_page.status_code == 403
    assert "Assistant is not among the rights you hold" in keys_page.text
    assert "Ask for the missing right." in keys_page.text
    assert "Your role may not use the assistant." not in keys_page.text

    # Positive controls: bob holds Export and Assistant
    bob = await _logged_in(server, "bob")
    bob_export = await bob.get("/c/customers/export?format=csv")
    assert bob_export.status_code == 200
    assert "text/csv" in bob_export.headers.get("content-type", "")

    bob_keys = await bob.get("/keys")
    assert bob_keys.status_code == 200
