"""End-to-end scenario tests for CLI cross-surface parity (admin <-> mcp):
- CLI-43: Shared database & service_collection between `beanie admin` and
  `beanie mcp` (role/user/token/history retain mutations & views).
- CLI-44: Identical account command verbs (`create`/`list`/`delete`/`revoke`)
  and rejected legacy verbs (`add`/`remove`) across `admin` and `mcp`.
- CLI-47: Shared TOML config enforces identical visible collections, default/max
  row limits, service_collection, and per-collection history_ttl across both
  the admin ASGI surface and the MCP toolbox surface."""

from __future__ import annotations

import asyncio
import datetime as dt
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx2
import pytest
from bson import ObjectId
from click.testing import CliRunner
from pymongo import MongoClient
from pymongo.database import Database

from beanie import Document
from beanie.executors import _common as common
from beanie.executors._admin_server import admin_command
from beanie.executors._config import shared_settings
from beanie.executors._mcp_server import mcp_command
from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.mcp import McpConfig, open_session
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")
pytest.importorskip("fastapi")


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


class OrderRow(Document):
    code: str
    amount: int

    class Settings:
        name = "orders"


class CustomerRow(Document):
    name: str

    class Settings:
        name = "customers"


def test_admin_and_mcp_share_accounts_tokens_and_history_records(
    sync_database: Database[Any],
):
    """CLI-43: Mutations made via `beanie admin` are visible and manageable via
    `beanie mcp` and vice versa on the same database and service_collection."""
    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    admin_base = [
        "admin",
        "--connection-string-env",
        "SHOP_URI",
        "--database",
        sync_database.name,
    ]
    mcp_base = [
        "mcp",
        "--connection-string-env",
        "SHOP_URI",
        "--database",
        sync_database.name,
    ]

    # 1. Create role ops and user ann via admin.
    r1 = runner.invoke(
        cli,
        [*admin_base, "role", "create", "ops", "--mode", "read-only"],
        catch_exceptions=False,
    )
    assert r1.exit_code == 0, r1.output
    r2 = runner.invoke(
        cli,
        [*admin_base, "user", "create", "ann", "--role", "ops"],
        catch_exceptions=False,
    )
    assert r2.exit_code == 0, r2.output

    # 2. List roles/users and create token t1 via mcp.
    mcp_roles = runner.invoke(
        cli, [*mcp_base, "role", "list"], catch_exceptions=False
    )
    assert mcp_roles.exit_code == 0, mcp_roles.output
    assert "ops" in mcp_roles.output

    mcp_users = runner.invoke(
        cli, [*mcp_base, "user", "list"], catch_exceptions=False
    )
    assert mcp_users.exit_code == 0, mcp_users.output
    assert "ann" in mcp_users.output

    mcp_tok = runner.invoke(
        cli,
        [*mcp_base, "token", "create", "ann", "--name", "t1"],
        catch_exceptions=False,
    )
    assert mcp_tok.exit_code == 0, mcp_tok.output
    assert re.search(r"[A-Za-z0-9_-]{24,}", mcp_tok.output)

    # 3. List tokens and revoke t1 via admin.
    adm_toks = runner.invoke(
        cli, [*admin_base, "token", "list", "ann"], catch_exceptions=False
    )
    assert adm_toks.exit_code == 0, adm_toks.output
    assert "t1" in adm_toks.output

    adm_rev = runner.invoke(
        cli,
        [*admin_base, "token", "revoke", "ann", "t1"],
        catch_exceptions=False,
    )
    assert adm_rev.exit_code == 0, adm_rev.output

    mcp_toks_after = runner.invoke(
        cli, [*mcp_base, "token", "list", "ann"], catch_exceptions=False
    )
    assert mcp_toks_after.exit_code == 0, mcp_toks_after.output
    assert "t1" not in mcp_toks_after.output

    # 4. history retain --dry-run produces identical summary on admin and mcp.
    sync_database[journal_collection("_beanie_admin")].insert_one(
        {
            "security": False,
            "action": "insert",
            "collection": "orders",
            "at": dt.datetime.now(dt.UTC) - dt.timedelta(days=1),
        }
    )
    adm_hist = runner.invoke(
        cli,
        [*admin_base, "history", "retain", "--ttl", "P90D", "--dry-run"],
        catch_exceptions=False,
    )
    mcp_hist = runner.invoke(
        cli,
        [*mcp_base, "history", "retain", "--ttl", "P90D", "--dry-run"],
        catch_exceptions=False,
    )
    assert adm_hist.exit_code == 0, adm_hist.output
    assert mcp_hist.exit_code == 0, mcp_hist.output
    assert adm_hist.output == mcp_hist.output


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_account_verbs_and_rejected_legacy_verbs_match_across_products(
    sync_database: Database[Any], product: str
):
    """CLI-44: Both `beanie admin` and `beanie mcp` expose identical
    create/list/delete/revoke verbs and refuse legacy add/remove with exit 2."""
    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    base = [
        product,
        "--connection-string-env",
        "SHOP_URI",
        "--database",
        sync_database.name,
    ]

    # Legacy verbs add/remove rejected with exit 2 on role/user/token.
    for group, legacy_verb in (
        ("role", "add"),
        ("role", "remove"),
        ("user", "add"),
        ("user", "remove"),
        ("token", "add"),
        ("token", "remove"),
    ):
        bad = runner.invoke(cli, [*base, group, legacy_verb])
        assert bad.exit_code == 2, (
            f"{product} {group} {legacy_verb}: {bad.output}"
        )
        assert "No such command" in bad.output

    # Canonical lifecycle works identically on both products.
    assert (
        runner.invoke(
            cli,
            [*base, "role", "create", "viewer", "--mode", "read-only"],
            catch_exceptions=False,
        ).exit_code
        == 0
    )
    assert (
        "viewer"
        in runner.invoke(
            cli, [*base, "role", "list"], catch_exceptions=False
        ).output
    )
    assert (
        runner.invoke(
            cli,
            [*base, "user", "create", "sam", "--role", "viewer"],
            catch_exceptions=False,
        ).exit_code
        == 0
    )
    assert (
        "sam"
        in runner.invoke(
            cli, [*base, "user", "list"], catch_exceptions=False
        ).output
    )
    assert (
        runner.invoke(
            cli,
            [*base, "token", "create", "sam", "--name", "cli"],
            catch_exceptions=False,
        ).exit_code
        == 0
    )
    assert (
        "cli"
        in runner.invoke(
            cli, [*base, "token", "list", "sam"], catch_exceptions=False
        ).output
    )
    assert (
        runner.invoke(
            cli,
            [*base, "token", "revoke", "sam", "cli"],
            catch_exceptions=False,
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli, [*base, "user", "delete", "sam"], catch_exceptions=False
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli, [*base, "role", "delete", "viewer"], catch_exceptions=False
        ).exit_code
        == 0
    )


async def test_shared_toml_enforces_identical_policy_on_admin_and_mcp(
    tmp_path: Path,
):
    """CLI-47: Shared TOML config sets service_collection, select_names,
    default_limit, max_limit, and per-collection history_ttl identically across
    admin ASGI and MCP toolbox surfaces."""
    shared_toml = tmp_path / "shared.toml"
    shared_toml.write_text(
        "[policy]\n"
        'service_collection = "_shared_svc"\n'
        "history = true\n"
        'history_ttl = "P180D"\n'
        'select_names = ["orders"]\n'
        "default_limit = 5\n"
        "max_limit = 10\n"
        "allow_hard_delete = false\n\n"
        "[collections.orders]\n"
        'history_ttl = "forever"\n',
        encoding="utf-8",
    )

    db_name = unique_database_name("scen_parity_shared")
    sync_client = MongoClient(server_dsn())
    raw_db = sync_client[db_name]
    try:
        raw_db["orders"].insert_many(
            [
                {"_id": ObjectId(), "code": f"ORD-{i:02d}", "amount": i}
                for i in range(30)
            ]
        )
        raw_db["customers"].insert_many(
            [{"_id": ObjectId(), "name": f"Cust-{i}"} for i in range(5)]
        )

        # Parse shared.toml via the real admin and mcp Click commands.
        admin_ctx = admin_command.make_context(
            "admin", ["--config", str(shared_toml)]
        )
        mcp_ctx = mcp_command.make_context(
            "mcp", ["--config", str(shared_toml)]
        )
        access_key = "shared-parity-key-1234567890"
        admin_cfg = AdminConfig(**shared_settings(admin_ctx), key=access_key)
        mcp_cfg = McpConfig(**shared_settings(mcp_ctx))

        assert admin_cfg.service_collection == "_shared_svc"
        assert mcp_cfg.service_collection == "_shared_svc"
        assert admin_cfg.default_limit == mcp_cfg.default_limit == 5
        assert admin_cfg.max_limit == mcp_cfg.max_limit == 10

        # 1 & 2. MCP surface and Admin ASGI surface sharing the same models/DB:
        #    only orders visible, customers refused, default limit 5, max limit 10.
        async with common.app_models(
            _server_base_uri(), db_name, [OrderRow, CustomerRow]
        ):
            async with open_session(
                _server_base_uri(),
                db_name,
                mcp_cfg,
                models=[OrderRow, CustomerRow],
            ) as session:
                toolbox = session.toolbox()
                described = await toolbox.call("describe", {})
                assert described["ok"] is True
                visible_mcp = sorted(
                    c["name"] for c in described["collections"]
                )
                assert visible_mcp == ["orders"]

                default_query = await toolbox.call(
                    "query", {"collection": "orders"}
                )
                assert default_query["ok"] is True
                default_rows = default_query.get(
                    "documents", default_query.get("rows", [])
                )
                assert len(default_rows) == 5

                capped_query = await toolbox.call(
                    "query", {"collection": "orders", "limit": 50}
                )
                assert capped_query["ok"] is True
                capped_rows = capped_query.get(
                    "documents", capped_query.get("rows", [])
                )
                assert len(capped_rows) == 10

                denied_cust = await toolbox.call(
                    "query", {"collection": "customers"}
                )
                assert denied_cust["ok"] is False

            admin_app = create_admin_app(
                admin_cfg,
                uri=_server_base_uri(),
                database_name=db_name,
                models=[OrderRow, CustomerRow],
            )
            async with (
                admin_app.router.lifespan_context(admin_app),
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=admin_app),
                    base_url="http://127.0.0.1",
                    follow_redirects=True,
                ) as client,
            ):
                idx = await client.get(f"/?key={access_key}")
                assert idx.status_code == 200
                assert "orders" in idx.text.lower()
                assert "/c/customers" not in idx.text

                denied_admin = await client.get(
                    f"/c/customers?key={access_key}"
                )
                assert denied_admin.status_code in (403, 404)

                default_page = await client.get(f"/c/orders?key={access_key}")
                assert default_page.status_code == 200
                assert (
                    len(set(re.findall(r"ORD-\d\d", default_page.text))) == 10
                )

                capped_page = await client.get(
                    f"/c/orders?per_page=50&key={access_key}"
                )
                assert capped_page.status_code == 200
                assert (
                    len(set(re.findall(r"ORD-\d\d", capped_page.text))) == 10
                )
                assert admin_app.state.admin.config.default_limit == 5
                assert admin_app.state.admin.config.max_limit == 10

        # 3. history retain --dry-run skips orders on both admin and mcp.
        raw_db[journal_collection("_shared_svc")].insert_one(
            {
                "security": False,
                "action": "insert",
                "collection": "orders",
                "at": dt.datetime.now(dt.UTC) - dt.timedelta(days=1),
            }
        )
        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        for product in ("admin", "mcp"):
            res = await asyncio.to_thread(
                runner.invoke,
                cli,
                [
                    product,
                    "--connection-string-env",
                    "SHOP_URI",
                    "--database",
                    db_name,
                    "--config",
                    str(shared_toml),
                    "history",
                    "retain",
                    "--ttl",
                    "P90D",
                    "--dry-run",
                ],
                catch_exceptions=False,
            )
            assert res.exit_code == 0, res.output
            assert "skipped (own value): 1" in res.output
            assert "collections: orders" in res.output
    finally:
        sync_client.drop_database(db_name)
        sync_client.close()
