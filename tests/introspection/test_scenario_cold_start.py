"""End-to-end scenario tests for cold-start CLI introspection journeys:
- CLI-01: Empty database (0 collections) through inspect, generate models,
  generate app, and diff against a minimal model module.
- CLI-02: Empty collection (0 docs) and MongoDB view through generate models."""

from __future__ import annotations

import ast
import contextlib
import json
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.scenario


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


@pytest.fixture
def empty_db():
    name = unique_database_name("scen_cold_empty")
    client = MongoClient(server_dsn())
    client.drop_database(name)
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


@pytest.fixture
def empty_and_view_db():
    name = unique_database_name("scen_cold_view")
    client = MongoClient(server_dsn())
    db = client[name]
    db.create_collection("empty")
    db["product"].insert_one({"sku": "SKU-1", "price": 10.0})
    db.create_collection(
        "product_view",
        viewOn="product",
        pipeline=[{"$project": {"sku": 1}}],
    )
    try:
        yield db
    finally:
        client.drop_database(name)
        client.close()


def test_cold_start_empty_database_lifecycle(empty_db, tmp_path: Path):
    """CLI-01: inspect, generate models, generate app, and diff on an empty DB."""
    env = {"SHOP_URI": _server_base_uri()}
    runner = CliRunner(env=env)

    # 1. Inspect empty database -> valid IR JSON with empty collections list.
    inspected = runner.invoke(
        cli,
        [
            "inspect",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            empty_db.name,
        ],
        catch_exceptions=False,
    )
    assert inspected.exit_code == 0, inspected.output
    ir = json.loads(inspected.stdout)
    assert ir["database"] == empty_db.name
    assert ir["collections"] == []

    # 2. Generate models --all --stdout -> valid Python with empty DOCUMENT_MODELS.
    generated_models = runner.invoke(
        cli,
        [
            "generate",
            "models",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            empty_db.name,
            "--all",
            "--stdout",
        ],
        catch_exceptions=False,
    )
    assert generated_models.exit_code == 0, generated_models.output
    ast.parse(generated_models.stdout)
    assert (
        "DOCUMENT_MODELS: list[type[Document]] = []" in generated_models.stdout
    )

    # 3. Generate app --all --out <dir> -> valid models.py, admin.py, app.py.
    app_dir = tmp_path / "cold_app"
    generated_app = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            empty_db.name,
            "--all",
            "--out",
            str(app_dir),
        ],
        catch_exceptions=False,
    )
    assert generated_app.exit_code == 0, generated_app.output
    for fname in ("models.py", "admin.py", "app.py"):
        fpath = app_dir / fname
        assert fpath.is_file(), f"missing {fname}"
        ast.parse(fpath.read_text(encoding="utf-8"))
    admin_src = (app_dir / "admin.py").read_text(encoding="utf-8")
    assert "ADMIN_REGISTRY" in admin_src
    assert "{}" in admin_src

    # 4. Diff against a minimal model module -> warning collection_missing.
    mod_name = f"cold_models_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{mod_name}.py").write_text(
        "from beanie import Document\n\nclass Note(Document):\n    title: str\n",
        encoding="utf-8",
    )
    with contextlib.chdir(tmp_path):
        diff_default = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                empty_db.name,
                "--models",
                mod_name,
            ],
            catch_exceptions=False,
        )
        assert diff_default.exit_code == 0, diff_default.output
        assert "collection_missing" in diff_default.stdout
        assert "Note" in diff_default.stdout

        diff_warning = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                empty_db.name,
                "--models",
                mod_name,
                "--fail-on",
                "warning",
            ],
            catch_exceptions=False,
        )
        assert diff_warning.exit_code == 1, diff_warning.output
        assert "collection_missing" in diff_warning.stdout


def test_empty_collection_warns_and_view_is_refused(empty_and_view_db):
    """CLI-02: empty collection warns on stderr; view exits 1 cleanly."""
    env = {"SHOP_URI": _server_base_uri()}
    runner = CliRunner(env=env)

    # 1. Empty collection emits class Empty(Document): and warns on stderr.
    empty_res = runner.invoke(
        cli,
        [
            "generate",
            "models",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            empty_and_view_db.name,
            "-c",
            "empty",
            "--stdout",
        ],
        catch_exceptions=False,
    )
    assert empty_res.exit_code == 0, empty_res.output
    assert "class Empty(Document):" in empty_res.stdout
    ast.parse(empty_res.stdout)
    assert "empty" in empty_res.stderr.lower()

    # 2. View exits 1 with "views are not supported yet" and no traceback.
    view_res = runner.invoke(
        cli,
        [
            "generate",
            "models",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            empty_and_view_db.name,
            "-c",
            "product_view",
            "--stdout",
        ],
        catch_exceptions=False,
    )
    assert view_res.exit_code == 1
    combined = view_res.stdout + view_res.stderr
    assert "views are not supported yet" in combined.lower()
    assert "Traceback" not in combined
