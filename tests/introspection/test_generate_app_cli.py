"""Feature tests for the `beanie generate` command group (`models` and `app`)
against a real MongoDB database and offline schema files."""

from __future__ import annotations

import ast
import contextlib
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from bson import ObjectId
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


@pytest.fixture
def seeded():
    name = unique_database_name("gen_app_cli")
    client = MongoClient(server_dsn())
    db = client[name]
    db["orders"].insert_many(
        [
            {
                "_id": ObjectId(),
                "code": f"ORD-{i}",
                "status": "paid" if i % 2 else "new",
                "total": 12.5 + i,
                "shipped": bool(i % 2),
            }
            for i in range(60)
        ]
    )
    db["customers"].insert_many(
        [
            {
                "_id": ObjectId(),
                "name": f"user-{i}",
                "email": f"user{i}@example.com",
                "active": True,
            }
            for i in range(5)
        ]
    )
    try:
        yield db
    finally:
        client.drop_database(name)
        client.close()


@pytest.fixture
def runner():
    return CliRunner(env={"BEANIE_URI": _server_base_uri()})


def test_generate_group_help_lists_models_and_app(runner: CliRunner):
    result = runner.invoke(cli, ["generate", "--help"])
    assert result.exit_code == 0, result.output
    assert "Commands:" in result.stdout
    commands_section = result.stdout.split("Commands:", 1)[1]
    assert "\n  models " in commands_section
    assert "\n  app " in commands_section


def test_generate_app_from_live_database_and_offline_schema(
    runner: CliRunner, seeded, tmp_path: Path
):
    out_dir = tmp_path / "shop_app"
    res = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--database",
            seeded.name,
            "--all",
            "--out",
            str(out_dir),
        ],
    )
    assert res.exit_code == 0, res.output
    for filename in ("models.py", "admin.py", "app.py"):
        path = out_dir / filename
        assert path.is_file(), f"missing {filename}"
        ast.parse(path.read_text(encoding="utf-8"), filename=filename)

    assert "class Orders(Document):" in (out_dir / "models.py").read_text(
        encoding="utf-8"
    )
    assert "DOCUMENT_MODELS" in (out_dir / "models.py").read_text(
        encoding="utf-8"
    )
    assert "class OrdersAdmin(ModelAdmin):" in (
        out_dir / "admin.py"
    ).read_text(encoding="utf-8")
    assert "create_admin_app" in (out_dir / "app.py").read_text(
        encoding="utf-8"
    )

    # Save schema and generate offline without any DB connection
    schema_path = tmp_path / "shop.schema.json"
    inspected = runner.invoke(
        cli,
        ["inspect", "--database", seeded.name, "--out", str(schema_path)],
    )
    assert inspected.exit_code == 0, inspected.output

    offline_dir = tmp_path / "offline_app"
    offline = CliRunner(env={"BEANIE_URI": ""}).invoke(
        cli,
        [
            "generate",
            "app",
            "--schema",
            str(schema_path),
            "--all",
            "--out",
            str(offline_dir),
        ],
    )
    assert offline.exit_code == 0, offline.output
    assert (offline_dir / "models.py").is_file()
    assert (offline_dir / "admin.py").is_file()
    assert (offline_dir / "app.py").is_file()


def test_generate_app_dry_run_and_overwrite_protection(
    runner: CliRunner, seeded, tmp_path: Path
):
    dry_dir = tmp_path / "dry_app"
    dry = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--database",
            seeded.name,
            "-c",
            "orders",
            "--out",
            str(dry_dir),
            "--dry-run",
        ],
    )
    assert dry.exit_code == 0, dry.output
    assert not dry_dir.exists()
    assert "models.py" in dry.stdout
    assert "admin.py" in dry.stdout
    assert "app.py" in dry.stdout
    assert "dry run" in dry.output

    # Create once, then verify overwrite is refused without --force
    out_dir = tmp_path / "protected_app"
    first = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--database",
            seeded.name,
            "-c",
            "orders",
            "--out",
            str(out_dir),
        ],
    )
    assert first.exit_code == 0, first.output
    sentinel = "# custom edit\n"
    (out_dir / "app.py").write_text(sentinel, encoding="utf-8")

    refused = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--database",
            seeded.name,
            "-c",
            "orders",
            "--out",
            str(out_dir),
        ],
    )
    assert refused.exit_code != 0
    assert "Traceback" not in refused.output
    assert "--force" in refused.output
    assert (out_dir / "app.py").read_text(encoding="utf-8") == sentinel

    forced = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--database",
            seeded.name,
            "-c",
            "orders",
            "--out",
            str(out_dir),
            "--force",
        ],
    )
    assert forced.exit_code == 0, forced.output
    assert (out_dir / "app.py").read_text(encoding="utf-8") != sentinel


def test_generate_app_mcp_auth_enums_and_default_out_dir(
    runner: CliRunner, seeded, tmp_path: Path
):
    with contextlib.chdir(tmp_path):
        res = runner.invoke(
            cli,
            [
                "generate",
                "app",
                "--database",
                seeded.name,
                "--all",
                "--mcp",
                "--auth",
                "--enums",
            ],
        )
        assert res.exit_code == 0, res.output
        default_dir = tmp_path / "beanie_app"
        assert (default_dir / "models.py").is_file()
        assert (default_dir / "admin.py").is_file()
        assert (default_dir / "app.py").is_file()
        models_src = (default_dir / "models.py").read_text(encoding="utf-8")
        app_src = (default_dir / "app.py").read_text(encoding="utf-8")
        assert "(str, _enum.Enum)" in models_src
        assert "open_session" in app_src
        assert "FastAPIAuth" in app_src


def test_generate_app_selection_and_usage_errors(
    runner: CliRunner, seeded, tmp_path: Path
):
    no_sel = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--database",
            seeded.name,
            "--out",
            str(tmp_path / "x"),
        ],
    )
    assert no_sel.exit_code != 0
    assert "--collection" in no_sel.output

    out_dir = tmp_path / "only_orders"
    selected = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--database",
            seeded.name,
            "--all",
            "--exclude",
            "customers",
            "--out",
            str(out_dir),
        ],
    )
    assert selected.exit_code == 0, selected.output
    assert "class Orders(Document):" in (out_dir / "models.py").read_text(
        encoding="utf-8"
    )
    assert "Customers" not in (out_dir / "models.py").read_text(
        encoding="utf-8"
    )
