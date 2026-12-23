"""End-to-end scenario tests for introspection negative, error, and recovery:
- CLI-37: Existing schema file, dangling symlink, syntax-broken models.py,
  existing generated app dir (--force vs no --force), and future ir_version: 999.
- CLI-41: Partial collection inspection failure (failCommand on one collection)
  records scrubbed error on the failing collection while inspecting healthy ones,
  and diff reports `inspection_failed` on the failing collection + accurate diff
  on the healthy collection."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pytest
from bson import ObjectId
from click.testing import CliRunner
from pymongo import AsyncMongoClient, MongoClient

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.scenario


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


def _uri_with_app_name(app_name: str) -> str:
    parts = urlsplit(server_dsn())
    query = dict(parse_qsl(parts.query))
    query["appName"] = app_name
    return urlunsplit(parts._replace(path="", query=urlencode(query)))


@pytest.fixture
def neg_db():
    name = unique_database_name("scen_intro_neg")
    client = MongoClient(server_dsn())
    db = client[name]
    db["orders"].insert_many(
        [
            {"_id": ObjectId(), "code": "ORD-1", "total": 10.0},
            {"_id": ObjectId(), "code": "ORD-2", "total": 20.0},
        ]
    )
    db["restricted"].insert_one({"_id": ObjectId(), "secret": "x"})
    try:
        yield db
    finally:
        client.drop_database(name)
        client.close()


def test_file_overwrite_symlink_syntax_and_future_ir_version_refusals(
    neg_db, tmp_path: Path
):
    """CLI-37: Existing files, dangling symlinks, syntax-broken module, existing
    app dir (--force vs no --force), and ir_version: 999 are all refused cleanly."""
    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    base_conn = [
        "--connection-string-env",
        "SHOP_URI",
        "--database",
        neg_db.name,
    ]

    # 1a. Existing schema.json refused without --force, overwritten with --force.
    existing_schema = tmp_path / "schema.json"
    existing_schema.write_text('{"sentinel": true}\n', encoding="utf-8")
    refused_schema = runner.invoke(
        cli, ["inspect", *base_conn, "--out", str(existing_schema)]
    )
    assert refused_schema.exit_code == 1, refused_schema.output
    assert "--force" in refused_schema.output
    assert "Traceback" not in refused_schema.output
    assert (
        existing_schema.read_text(encoding="utf-8") == '{"sentinel": true}\n'
    )

    forced_schema = runner.invoke(
        cli,
        ["inspect", *base_conn, "--out", str(existing_schema), "--force"],
        catch_exceptions=False,
    )
    assert forced_schema.exit_code == 0, forced_schema.output
    parsed_schema = json.loads(existing_schema.read_text(encoding="utf-8"))
    assert "collections" in parsed_schema

    # 1b. Dangling symlink refused without --force, replaced with --force.
    dangling_link = tmp_path / "link.json"
    dangling_link.symlink_to(tmp_path / "nowhere.json")
    refused_link = runner.invoke(
        cli, ["inspect", *base_conn, "--out", str(dangling_link)]
    )
    assert refused_link.exit_code == 1, refused_link.output
    assert "--force" in refused_link.output
    assert "Traceback" not in refused_link.output
    assert dangling_link.is_symlink()
    assert not dangling_link.exists()

    forced_link = runner.invoke(
        cli,
        ["inspect", *base_conn, "--out", str(dangling_link), "--force"],
        catch_exceptions=False,
    )
    assert forced_link.exit_code == 0, forced_link.output
    assert json.loads(dangling_link.read_text(encoding="utf-8"))["collections"]

    # 2. Syntax-broken broken.py refused by generate models --out, untouched.
    broken_py = tmp_path / "broken.py"
    broken_src = "class Broken(:\n    pass\n"
    broken_py.write_text(broken_src, encoding="utf-8")
    refused_broken = runner.invoke(
        cli,
        [
            "generate",
            "models",
            "--schema",
            str(existing_schema),
            "--all",
            "--out",
            str(broken_py),
        ],
    )
    assert refused_broken.exit_code == 1, refused_broken.output
    assert "Traceback" not in refused_broken.output
    assert broken_py.read_text(encoding="utf-8") == broken_src

    # 3. Existing generated app dir with custom app.py refused without --force,
    # replaced with --force.
    app_dir = tmp_path / "existing_app"
    app_dir.mkdir()
    custom_app = app_dir / "app.py"
    custom_app.write_text("# custom user app\n", encoding="utf-8")
    refused_app = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--schema",
            str(existing_schema),
            "--all",
            "--out",
            str(app_dir),
        ],
    )
    assert refused_app.exit_code == 1, refused_app.output
    assert "--force" in refused_app.output
    assert "Traceback" not in refused_app.output
    assert custom_app.read_text(encoding="utf-8") == "# custom user app\n"

    forced_app = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--schema",
            str(existing_schema),
            "--all",
            "--out",
            str(app_dir),
            "--force",
        ],
        catch_exceptions=False,
    )
    assert forced_app.exit_code == 0, forced_app.output
    assert "create_app" in custom_app.read_text(encoding="utf-8")

    # 4. Schema JSON with ir_version: 999 refused cleanly with upgrade hint.
    future_schema = tmp_path / "future.json"
    future_payload = dict(parsed_schema)
    future_payload["ir_version"] = 999
    future_schema.write_text(json.dumps(future_payload), encoding="utf-8")

    mod_name = f"cli37_mod_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{mod_name}.py").write_text(
        "from beanie import Document\n\n"
        "class Orders(Document):\n"
        "    code: str\n"
        "    total: float\n"
        "    class Settings:\n"
        '        name = "orders"\n',
        encoding="utf-8",
    )

    gen_future = runner.invoke(
        cli, ["generate", "models", "--schema", str(future_schema), "--all"]
    )
    assert gen_future.exit_code == 1, gen_future.output
    assert "999" in gen_future.output
    assert "upgrade" in gen_future.output.lower()
    assert "Traceback" not in gen_future.output

    with contextlib.chdir(tmp_path):
        diff_future = runner.invoke(
            cli,
            ["diff", "--models", mod_name, "--schema", str(future_schema)],
        )
    assert diff_future.exit_code == 1, diff_future.output
    assert "999" in diff_future.output
    assert "upgrade" in diff_future.output.lower()
    assert "Traceback" not in diff_future.output


async def test_partial_collection_failure_records_error_and_diff_reports_inspection_failed(
    neg_db, tmp_path: Path
):
    """CLI-41: Failing inspection on `restricted` (via failCommand) still
    inspects `orders` and exits 0; `beanie diff` reports `inspection_failed` on
    `restricted` while accurately diffing `orders`."""
    app_name = unique_app_name()
    fp_client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=app_name
    )
    schema_path = tmp_path / "partial.schema.json"
    runner = CliRunner()

    try:
        async with failpoint(
            fp_client,
            data={
                "failCommands": ["find", "aggregate"],
                "errorCode": 13,
                "errmsg": "not authorized on restricted",
                "namespace": f"{neg_db.name}.restricted",
            },
        ):
            fp_uri = _uri_with_app_name(app_name)
            inspected = await asyncio.to_thread(
                runner.invoke,
                cli,
                [
                    "inspect",
                    "--connection-string",
                    fp_uri,
                    "--database",
                    neg_db.name,
                    "--strategy",
                    "full",
                    "--out",
                    str(schema_path),
                ],
                catch_exceptions=False,
            )
            assert inspected.exit_code == 0, inspected.output
    finally:
        await fp_client.close()

    data = json.loads(schema_path.read_text(encoding="utf-8"))
    by_name = {c["name"]: c for c in data["collections"]}
    assert "orders" in by_name
    assert "restricted" in by_name
    assert by_name["orders"].get("error") is None
    assert {f["name"] for f in by_name["orders"]["root"]["fields"]} == {
        "code",
        "total",
    }
    assert by_name["restricted"]["error"] is not None

    # Diff with models covering both `orders` (matching) and `restricted`.
    mod_name = f"cli41_mod_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{mod_name}.py").write_text(
        "from beanie import Document\n\n"
        "class Orders(Document):\n"
        "    code: str\n"
        "    total: float\n"
        "    class Settings:\n"
        '        name = "orders"\n\n'
        "class Restricted(Document):\n"
        "    secret: str\n"
        "    class Settings:\n"
        '        name = "restricted"\n',
        encoding="utf-8",
    )

    with contextlib.chdir(tmp_path):
        diffed = runner.invoke(
            cli,
            [
                "diff",
                "--models",
                mod_name,
                "--schema",
                str(schema_path),
                "--format",
                "json",
            ],
            catch_exceptions=False,
        )
    assert diffed.exit_code == 1, diffed.output
    report = json.loads(diffed.stdout)
    items = report["items"]
    assert any(
        item["collection"] == "restricted"
        and item["kind"] == "inspection_failed"
        and item["severity"] == "error"
        for item in items
    )
    assert not any(item["collection"] == "orders" for item in items)
