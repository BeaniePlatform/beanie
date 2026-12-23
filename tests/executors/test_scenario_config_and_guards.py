"""End-to-end scenario tests for CLI config precedence, startup guards, and --root:
- CLI-24: 3-bucket config precedence (`--database` > `BEANIE_DB` > URI path DB,
  `--config` > `BEANIE_CONFIG`, CLI `--host`/`--run` > TOML).
- CLI-25: `BEANIE_DB` > `BEANIE_DB_NAME` > `BEANIE_DATABASE_NAME` precedence
  and `--database` override across role, user, token, and history retain.
- CLI-26: `beanie admin` startup guards (local non-loopback, missing/short secret,
  server plain HTTP login, server 0 users).
- CLI-27: `beanie mcp` startup guards (server on stdio, local HTTP non-loopback,
  server HTTP 0 users, `[mcp.local]` invalid vs valid rights).
- CLI-30: `beanie --root <proj>` vs without `--root` across diff, sensitive,
  and compat check."""

from __future__ import annotations

import contextlib
import datetime as dt
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from click.testing import CliRunner
from pydantic import TypeAdapter, ValidationError
from pymongo import MongoClient
from pymongo.database import Database

from beanie.executors._admin_server import admin_command
from beanie.executors._config import shared_settings
from beanie.executors._mcp_server import (
    local_role_from_config,
    mcp_command,
)
from beanie.executors.cli import cli
from beanie.platform.access._accounts import ServiceCollectionName
from beanie.platform.access._journal import Keep, journal_collection
from beanie.platform.admin import AdminConfig
from beanie.platform.mcp import McpConfig
from tests.support.database import (
    dsn_with_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

DB_ENV_NAMES = ("BEANIE_DB", "BEANIE_DB_NAME", "BEANIE_DATABASE_NAME")
HISTORY_STORE = "_beanie_admin"


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


def _write_minimal_models(folder: Path, prefix: str = "cfg_mod") -> str:
    mod_name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    (folder / f"{mod_name}.py").write_text(
        "from beanie import Document\n\n"
        "class Order(Document):\n"
        "    code: str\n"
        "    class Settings:\n"
        '        name = "orders"\n',
        encoding="utf-8",
    )
    return mod_name


@pytest.fixture(autouse=True)
def _clean_db_and_config_env(monkeypatch: Any) -> None:
    for var in (*DB_ENV_NAMES, "BEANIE_CONFIG", "BEANIE_SECRET"):
        monkeypatch.delenv(var, raising=False)


def _server_toml(run: str, bind_addr: str, service_collection: str) -> str:
    return (
        f'run = "{run}"\n\n'
        "[server]\n"
        f'host = "{bind_addr}"\n\n'
        "[policy]\n"
        f'service_collection = "{service_collection}"\n'
    )


def test_three_bucket_config_precedence(
    sync_database: Database[Any], tmp_path: Path
):
    """CLI-24: --database > BEANIE_DB > URI path, --config > BEANIE_CONFIG, CLI > TOML."""
    mod_name = _write_minimal_models(tmp_path, "prec_mod")
    env_toml = tmp_path / "env.toml"
    env_toml.write_text(
        _server_toml("server", "0.0.0.0", "_env_svc"),
        encoding="utf-8",
    )
    cli_toml = tmp_path / "cli.toml"
    cli_toml.write_text(
        _server_toml("local", "127.0.0.1", "_cli_svc"),
        encoding="utf-8",
    )

    uri_db_name = unique_database_name("uri_ignored")
    wrong_db_name = unique_database_name("env_ignored")
    env = {
        "BEANIE_CONFIG": str(env_toml),
        "BEANIE_DB": wrong_db_name,
        "CUSTOM_URI": dsn_with_database(uri_db_name),
    }
    runner = CliRunner(env=env)

    # 1. --database beats BEANIE_DB & URI path; --config beats BEANIE_CONFIG.
    r1 = runner.invoke(
        cli,
        [
            "admin",
            "--connection-string-env",
            "CUSTOM_URI",
            "--database",
            sync_database.name,
            "--config",
            str(cli_toml),
            "role",
            "create",
            "r1",
            "--mode",
            "read-only",
        ],
        catch_exceptions=False,
    )
    assert r1.exit_code == 0, r1.output
    assert (
        journal_collection("_cli_svc") in sync_database.list_collection_names()
    )
    listed_cli = runner.invoke(
        cli,
        [
            "admin",
            "--connection-string-env",
            "CUSTOM_URI",
            "--database",
            sync_database.name,
            "--config",
            str(cli_toml),
            "role",
            "list",
        ],
        catch_exceptions=False,
    )
    assert listed_cli.exit_code == 0, listed_cli.output
    assert "r1" in listed_cli.output
    assert (
        journal_collection("_env_svc")
        not in sync_database.list_collection_names()
    )

    with contextlib.chdir(tmp_path):
        # 2. CLI --host 0.0.0.0 beats TOML host=127.0.0.1 -> local loopback guard triggers.
        host_guard = runner.invoke(
            cli,
            [
                "admin",
                "--connection-string-env",
                "CUSTOM_URI",
                "--database",
                sync_database.name,
                "--config",
                str(cli_toml),
                "--models",
                mod_name,
                "--host",
                "0.0.0.0",
            ],
            catch_exceptions=False,
        )
        assert host_guard.exit_code == 1
        assert "--run server" in host_guard.output
        assert "Traceback" not in host_guard.output

        # 3. CLI --run server beats TOML run=local -> server-over-stdio guard triggers.
        mcp_guard = runner.invoke(
            cli,
            [
                "mcp",
                "--connection-string-env",
                "CUSTOM_URI",
                "--database",
                sync_database.name,
                "--config",
                str(cli_toml),
                "--models",
                mod_name,
                "--run",
                "server",
            ],
            catch_exceptions=False,
        )
        assert mcp_guard.exit_code == 1
        assert "--transport http" in mcp_guard.output
        assert "Traceback" not in mcp_guard.output

        # 4. Without --config, BEANIE_CONFIG=env.toml takes effect (service_collection=_env_svc).
        r_env = runner.invoke(
            cli,
            [
                "admin",
                "--connection-string-env",
                "CUSTOM_URI",
                "--database",
                sync_database.name,
                "role",
                "create",
                "r_env",
                "--mode",
                "read-only",
            ],
            catch_exceptions=False,
        )
        assert r_env.exit_code == 0, r_env.output
        assert (
            journal_collection("_env_svc")
            in sync_database.list_collection_names()
        )
        listed_env = runner.invoke(
            cli,
            [
                "admin",
                "--connection-string-env",
                "CUSTOM_URI",
                "--database",
                sync_database.name,
                "role",
                "list",
            ],
            catch_exceptions=False,
        )
        assert listed_env.exit_code == 0, listed_env.output
        assert "r_env" in listed_env.output


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_database_env_precedence_and_flag_override(product: str):
    """CLI-25: BEANIE_DB > BEANIE_DB_NAME > BEANIE_DATABASE_NAME and --database override."""
    client: MongoClient[Any] = MongoClient(server_dsn())
    db_primary = unique_database_name("env_p1")
    db_secondary = unique_database_name("env_p2")
    db_tertiary = unique_database_name("env_p3")
    db_flag = unique_database_name("env_flag")
    try:
        # 1. Each alias works standalone across role, user, token, history retain.
        for var, target in (
            ("BEANIE_DB", db_primary),
            ("BEANIE_DB_NAME", db_secondary),
            ("BEANIE_DATABASE_NAME", db_tertiary),
        ):
            runner = CliRunner(env={var: target})
            base = [product, "--connection-string", server_dsn()]
            assert (
                runner.invoke(
                    cli, [*base, "role", "create", "ed", "--preset", "editor"]
                ).exit_code
                == 0
            )
            assert (
                runner.invoke(
                    cli, [*base, "user", "create", "ann", "--role", "ed"]
                ).exit_code
                == 0
            )
            assert (
                runner.invoke(
                    cli, [*base, "token", "create", "ann", "--name", "tok1"]
                ).exit_code
                == 0
            )
            tl = runner.invoke(cli, [*base, "token", "list", "ann"])
            assert tl.exit_code == 0, tl.output
            assert "tok1" in tl.output

            at = dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
            client[target][journal_collection(HISTORY_STORE)].insert_one(
                {"security": False, "action": "probe", "at": at}
            )
            hr = runner.invoke(
                cli, [*base, "history", "retain", "--ttl", "90d", "--dry-run"]
            )
            assert hr.exit_code == 0, hr.output
            assert "would be stamped: 1" in hr.output

        # 2. Precedence: BEANIE_DB > BEANIE_DB_NAME > BEANIE_DATABASE_NAME.
        all_three = CliRunner(
            env={
                "BEANIE_DB": db_primary,
                "BEANIE_DB_NAME": db_secondary,
                "BEANIE_DATABASE_NAME": db_tertiary,
            }
        )
        r_p1 = all_three.invoke(
            cli,
            [
                product,
                "--connection-string",
                server_dsn(),
                "role",
                "create",
                "winner1",
                "--mode",
                "read-only",
            ],
        )
        assert r_p1.exit_code == 0, r_p1.output
        assert (
            "winner1"
            in CliRunner()
            .invoke(
                cli,
                [
                    product,
                    "--connection-string",
                    server_dsn(),
                    "--database",
                    db_primary,
                    "role",
                    "list",
                ],
            )
            .output
        )
        assert (
            "winner1"
            not in CliRunner()
            .invoke(
                cli,
                [
                    product,
                    "--connection-string",
                    server_dsn(),
                    "--database",
                    db_secondary,
                    "role",
                    "list",
                ],
            )
            .output
        )

        two_aliases = CliRunner(
            env={
                "BEANIE_DB_NAME": db_secondary,
                "BEANIE_DATABASE_NAME": db_tertiary,
            }
        )
        r_p2 = two_aliases.invoke(
            cli,
            [
                product,
                "--connection-string",
                server_dsn(),
                "role",
                "create",
                "winner2",
                "--mode",
                "read-only",
            ],
        )
        assert r_p2.exit_code == 0, r_p2.output
        assert (
            "winner2"
            in CliRunner()
            .invoke(
                cli,
                [
                    product,
                    "--connection-string",
                    server_dsn(),
                    "--database",
                    db_secondary,
                    "role",
                    "list",
                ],
            )
            .output
        )
        assert (
            "winner2"
            not in CliRunner()
            .invoke(
                cli,
                [
                    product,
                    "--connection-string",
                    server_dsn(),
                    "--database",
                    db_tertiary,
                    "role",
                    "list",
                ],
            )
            .output
        )

        # 3. --database overrides BEANIE_DB across role, user, token, history retain.
        override = CliRunner(env={"BEANIE_DB": db_primary})
        base_flag = [
            product,
            "--connection-string",
            server_dsn(),
            "--database",
            db_flag,
        ]
        assert (
            override.invoke(
                cli,
                [*base_flag, "role", "create", "ops", "--preset", "editor"],
            ).exit_code
            == 0
        )
        assert (
            override.invoke(
                cli, [*base_flag, "user", "create", "bob", "--role", "ops"]
            ).exit_code
            == 0
        )
        assert (
            override.invoke(
                cli, [*base_flag, "token", "create", "bob", "--name", "cli"]
            ).exit_code
            == 0
        )
        assert (
            "cli"
            in override.invoke(
                cli, [*base_flag, "token", "list", "bob"]
            ).output
        )
        at = dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
        client[db_flag][journal_collection(HISTORY_STORE)].insert_one(
            {"security": False, "action": "flag_probe", "at": at}
        )
        hr_flag = override.invoke(
            cli, [*base_flag, "history", "retain", "--ttl", "90d", "--dry-run"]
        )
        assert hr_flag.exit_code == 0, hr_flag.output
        assert "would be stamped: 1" in hr_flag.output
    finally:
        for name in (db_primary, db_secondary, db_tertiary, db_flag):
            client.drop_database(name)
        client.close()


def test_admin_startup_guards(sync_database: Database[Any], tmp_path: Path):
    """CLI-26: admin local loopback, missing/short secret, plain HTTP login, 0 users."""
    mod_name = _write_minimal_models(tmp_path, "adm_guard")
    base = [
        "admin",
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--models",
        mod_name,
    ]
    with contextlib.chdir(tmp_path):
        # 1. local mode on non-loopback host -> refuses, hints --run server
        r1 = CliRunner().invoke(
            cli, [*base, "--run", "local", "--host", "0.0.0.0"]
        )
        assert r1.exit_code == 1
        assert "--run server" in r1.output
        assert "Traceback" not in r1.output

        # 2. server mode with unset BEANIE_SECRET and 16-char BEANIE_SECRET
        r2a = CliRunner().invoke(cli, [*base, "--run", "server"])
        assert r2a.exit_code == 1
        assert "BEANIE_SECRET" in r2a.output
        assert "Traceback" not in r2a.output

        r2b = CliRunner(env={"BEANIE_SECRET": "short-secret-16c"}).invoke(
            cli, [*base, "--run", "server"]
        )
        assert r2b.exit_code == 1
        assert "BEANIE_SECRET" in r2b.output
        assert "Traceback" not in r2b.output

        # 3. server mode on 0.0.0.0 with 48-char secret and no TLS/proxy/insecure_cookies
        long_secret = "s" * 48
        r3 = CliRunner(env={"BEANIE_SECRET": long_secret}).invoke(
            cli, [*base, "--run", "server", "--host", "0.0.0.0"]
        )
        assert r3.exit_code == 1
        out3 = r3.output.lower()
        assert (
            "tls" in out3
            or "proxy_headers" in out3
            or "insecure_cookies" in out3
        )
        assert "Traceback" not in r3.output

        # 4. server mode on 127.0.0.1 with 48-char secret and 0 users in DB
        r4 = CliRunner(env={"BEANIE_SECRET": long_secret}).invoke(
            cli, [*base, "--run", "server", "--host", "127.0.0.1"]
        )
        assert r4.exit_code == 1
        assert "beanie admin user create" in r4.output
        assert "Traceback" not in r4.output


def test_mcp_startup_guards_and_local_role_config(
    sync_database: Database[Any], tmp_path: Path
):
    """CLI-27: mcp server-over-stdio, local HTTP loopback, 0 users, [mcp.local] rights."""
    mod_name = _write_minimal_models(tmp_path, "mcp_guard")
    base = [
        "mcp",
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--models",
        mod_name,
    ]
    with contextlib.chdir(tmp_path):
        # 1. server mode on stdio -> refuses hinting --transport http
        r1 = CliRunner().invoke(
            cli, [*base, "--run", "server", "--transport", "stdio"]
        )
        assert r1.exit_code == 1
        assert "--transport http" in r1.output
        assert "Traceback" not in r1.output

        # 2. local mode over http on non-loopback -> refuses
        r2 = CliRunner().invoke(
            cli,
            [
                *base,
                "--run",
                "local",
                "--transport",
                "http",
                "--host",
                "0.0.0.0",
            ],
        )
        assert r2.exit_code == 1
        assert "--run server" in r2.output
        assert "Traceback" not in r2.output

        # 3. server mode over http with 0 users -> refuses hinting user create
        r3 = CliRunner().invoke(
            cli, [*base, "--run", "server", "--transport", "http"]
        )
        assert r3.exit_code == 1
        assert "beanie mcp user create" in r3.output
        assert "Traceback" not in r3.output

        # 4a. [mcp.local] with invalid right -> exits 1 listing valid data rights
        bad_toml = tmp_path / "bad_mcp_local.toml"
        bad_toml.write_text(
            '[mcp.local]\nmode = "no-delete"\ncollections = "selected"\n'
            'select_names = ["orders"]\nrights = ["$tools:notebook-direct"]\n',
            encoding="utf-8",
        )
        r4_bad = CliRunner().invoke(cli, [*base, "--config", str(bad_toml)])
        assert r4_bad.exit_code == 1
        assert "read" in r4_bad.output
        assert "Traceback" not in r4_bad.output

        # 4b. [mcp.local] with valid select_names + rights builds the exact AccessRole.
        good_toml = tmp_path / "good_mcp_local.toml"
        good_toml.write_text(
            '[mcp.local]\nmode = "no-delete"\ncollections = "selected"\n'
            'select_names = ["orders"]\nrights = ["read", "update"]\n',
            encoding="utf-8",
        )
        ctx = mcp_command.make_context(
            "mcp",
            ["--config", str(good_toml), "--models", mod_name],
        )
        role = local_role_from_config(ctx)
        assert role.mode.value == "no-delete"
        assert role.collections.value == "selected"
        assert len(role.select) == 1
        assert any(m.matches("orders") for m in role.select)
        assert not any(m.matches("customers") for m in role.select)
        assert {r.value for r in role.rights} == {"read", "update"}


def test_root_option_controls_project_model_imports(
    sync_database: Database[Any], tmp_path: Path
):
    """CLI-30: --root <proj> imports shop.models across diff, sensitive, compat check."""
    proj = tmp_path / "proj"
    pkg_name = f"shop_{uuid.uuid4().hex[:8]}"
    pkg_dir = proj / pkg_name
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "models.py").write_text(
        "from beanie import Document\n\n"
        "class Product(Document):\n"
        "    name: str\n"
        "    class Settings:\n"
        '        name = "products"\n',
        encoding="utf-8",
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    sync_database["products"].insert_one({"name": "Mug"})
    mod_path = f"{pkg_name}.models"
    runner = CliRunner(env={"URI": _server_base_uri()})

    with contextlib.chdir(elsewhere):
        # Without --root -> all 3 commands fail with could not import and hint.
        for cmd in (
            [
                "diff",
                "--connection-string-env",
                "URI",
                "--database",
                sync_database.name,
                "--models",
                mod_path,
            ],
            ["sensitive", "--models", mod_path],
            [
                "compat",
                "check",
                "--connection-string-env",
                "URI",
                "--database",
                sync_database.name,
                "--models",
                mod_path,
            ],
        ):
            fail = runner.invoke(cli, cmd)
            assert fail.exit_code == 1, f"{cmd}: {fail.output}"
            assert f"could not import '{mod_path}'" in fail.output
            assert "--root" in fail.output or "PYTHONPATH" in fail.output
            assert "Traceback" not in fail.output

        # With --root <proj> -> all 3 commands import cleanly and exit 0.
        try:
            for cmd in (
                [
                    "--root",
                    str(proj),
                    "diff",
                    "--connection-string-env",
                    "URI",
                    "--database",
                    sync_database.name,
                    "--models",
                    mod_path,
                ],
                ["--root", str(proj), "sensitive", "--models", mod_path],
                [
                    "--root",
                    str(proj),
                    "compat",
                    "check",
                    "--connection-string-env",
                    "URI",
                    "--database",
                    sync_database.name,
                    "--models",
                    mod_path,
                ],
            ):
                ok = runner.invoke(cli, cmd, catch_exceptions=False)
                assert ok.exit_code == 0, f"{cmd}: {ok.output}"
        finally:
            if str(proj) in sys.path:
                sys.path.remove(str(proj))


def test_custom_service_collection_policy_history_ttl_and_invalid_values(
    sync_database: Database[Any], tmp_path: Path
):
    """CLI-29: custom service_collection, [policy] settings, per-collection
    history_ttl='forever' skip in history retain, and loud rejection of
    invalid history_ttl and illegal MongoDB service_collection names."""
    cfg_path = tmp_path / "custom.toml"
    cfg_path.write_text(
        "[policy]\n"
        'service_collection = "_custom_admin"\n'
        "history = true\n"
        'history_ttl = "P180D"\n'
        "default_limit = 10\n"
        "max_limit = 50\n"
        "max_time_ms = 5000\n"
        "max_scan_docs = 500\n"
        "allow_hard_delete = true\n\n"
        "[collections.orders]\n"
        'history_ttl = "forever"\n',
        encoding="utf-8",
    )

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})

    # 0. Verify all [policy] and [collections.orders] settings parse into
    # both AdminConfig and McpConfig with exact values.
    for door_name, command, cfg_cls in (
        ("admin", admin_command, AdminConfig),
        ("mcp", mcp_command, McpConfig),
    ):
        ctx = command.make_context(door_name, ["--config", str(cfg_path)])
        parsed = cfg_cls(**shared_settings(ctx))
        assert parsed.service_collection == "_custom_admin"
        assert parsed.history is True
        assert parsed.history_ttl == dt.timedelta(days=180)
        assert parsed.default_limit == 10
        assert parsed.max_limit == 50
        assert parsed.max_time_ms == 5000
        assert parsed.max_scan_docs == 500
        assert parsed.allow_hard_delete is True
        assert parsed.collections["orders"].history_ttl is Keep.FOREVER

    # 1. Create role via admin and list via mcp -> stored in _custom_admin_roles.
    created = runner.invoke(
        cli,
        [
            "admin",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            sync_database.name,
            "--config",
            str(cfg_path),
            "role",
            "create",
            "support",
            "--mode",
            "read-only",
        ],
        catch_exceptions=False,
    )
    assert created.exit_code == 0, created.output
    assert (
        sync_database["_custom_admin_roles"].find_one({"name": "support"})
        is not None
    )
    assert (
        sync_database["_beanie_admin_roles"].find_one({"name": "support"})
        is None
    )

    listed = runner.invoke(
        cli,
        [
            "mcp",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            sync_database.name,
            "--config",
            str(cfg_path),
            "role",
            "list",
        ],
        catch_exceptions=False,
    )
    assert listed.exit_code == 0, listed.output
    assert "support" in listed.output

    # 2. history retain --dry-run skips orders (custom history_ttl='forever')
    # unless --collection orders is passed explicitly.
    now = dt.datetime.now(dt.UTC)
    sync_database[journal_collection("_custom_admin")].insert_many(
        [
            {
                "security": False,
                "action": "insert",
                "collection": "orders",
                "at": now - dt.timedelta(days=1),
                "user": "alice",
            },
            {
                "security": False,
                "action": "insert",
                "collection": "customers",
                "at": now - dt.timedelta(days=1),
                "user": "alice",
            },
        ]
    )

    retain_default = runner.invoke(
        cli,
        [
            "admin",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            sync_database.name,
            "--config",
            str(cfg_path),
            "history",
            "retain",
            "--ttl",
            "P90D",
            "--dry-run",
        ],
        catch_exceptions=False,
    )
    assert retain_default.exit_code == 0, retain_default.output
    assert "skipped (own value): 1" in retain_default.output
    assert "collections: orders" in retain_default.output

    retain_explicit = runner.invoke(
        cli,
        [
            "admin",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            sync_database.name,
            "--config",
            str(cfg_path),
            "history",
            "retain",
            "--ttl",
            "P90D",
            "--collection",
            "orders",
            "--dry-run",
        ],
        catch_exceptions=False,
    )
    assert retain_explicit.exit_code == 0, retain_explicit.output
    assert "matched: 1" in retain_explicit.output
    assert "skipped (own value): 0" in retain_explicit.output

    # 3a. Invalid history_ttl = "not-a-ttl" exits 1 cleanly.
    bad_ttl = tmp_path / "bad_ttl.toml"
    bad_ttl.write_text(
        '[policy]\nhistory_ttl = "not-a-ttl"\n', encoding="utf-8"
    )
    mod_name = _write_minimal_models(tmp_path, "cli29_mod")
    with contextlib.chdir(tmp_path):
        ttl_res = runner.invoke(
            cli,
            [
                "admin",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                sync_database.name,
                "--config",
                str(bad_ttl),
                "--models",
                mod_name,
            ],
        )
    assert ttl_res.exit_code == 1, ttl_res.output
    assert "history_ttl" in ttl_res.output
    assert "not-a-ttl" in ttl_res.output
    assert "not a valid duration" in ttl_res.output
    assert "Traceback" not in ttl_res.output

    # 3b. Illegal MongoDB service_collection names and length boundaries are
    # validated by ServiceCollectionName and rejected cleanly across admin/mcp
    # subcommands and server commands with no traceback.
    svc_adapter = TypeAdapter(ServiceCollectionName)
    assert svc_adapter.validate_python("_ok") == "_ok"
    with pytest.raises(ValidationError, match="at least 3 characters"):
        svc_adapter.validate_python("ab")

    bad_cases = (
        ("bad$name", "$"),
        ("system.users", "system."),
        ("bad\x00name", "null"),
        ("ab", "at least 3"),
    )
    for bad_name, expected_reason in bad_cases:
        with pytest.raises(ValidationError) as exc_info:
            svc_adapter.validate_python(bad_name)
        assert expected_reason in str(exc_info.value).lower(), str(
            exc_info.value
        )

        bad_svc = tmp_path / f"bad_svc_{abs(hash(bad_name))}.toml"
        escaped = bad_name.replace("\x00", "\\u0000")
        bad_svc.write_text(
            f'[policy]\nservice_collection = "{escaped}"\n',
            encoding="utf-8",
        )
        # Subcommand (Connection.__post_init__ path)
        svc_res = runner.invoke(
            cli,
            [
                "admin",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                sync_database.name,
                "--config",
                str(bad_svc),
                "role",
                "list",
            ],
        )
        assert svc_res.exit_code == 1, (
            f"expected exit 1 for service_collection={bad_name!r}, "
            f"got {svc_res.exit_code}: {svc_res.output}"
        )
        assert "service_collection" in svc_res.output
        assert expected_reason in svc_res.output.lower(), svc_res.output
        assert "set service_collection in [policy]" in svc_res.output
        assert "Traceback" not in svc_res.output

        # Server commands (PolicySettings / AdminConfig & McpConfig paths)
        with contextlib.chdir(tmp_path):
            for door in ("admin", "mcp"):
                srv_res = runner.invoke(
                    cli,
                    [
                        door,
                        "--connection-string-env",
                        "SHOP_URI",
                        "--database",
                        sync_database.name,
                        "--config",
                        str(bad_svc),
                        "--models",
                        mod_name,
                    ],
                )
                assert srv_res.exit_code == 1, (
                    f"{door} expected exit 1 for {bad_name!r}, "
                    f"got {srv_res.exit_code}: {srv_res.output}"
                )
                assert "service_collection" in srv_res.output
                assert expected_reason in srv_res.output.lower(), (
                    srv_res.output
                )
                assert "Traceback" not in srv_res.output
