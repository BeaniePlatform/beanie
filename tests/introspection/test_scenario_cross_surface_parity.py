"""End-to-end scenario tests for CLI vs Python API and live vs offline parity:
- CLI-45: CLI JSON outputs match direct Python API results field-for-field
  across `inspect`, `diff`, `sensitive`, and `compat check`.
- CLI-46: Live DB and offline `--schema` produce byte-identical `models.py`,
  `admin.py`, `app.py`, and JSON diff reports."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from bson import Binary, ObjectId
from click.testing import CliRunner
from pymongo import ASCENDING, AsyncMongoClient, MongoClient

from beanie import Document, compat
from beanie.executors._compat import report_json
from beanie.executors.cli import cli
from beanie.fields import Sensitive
from beanie.platform.introspection._diff import diff_schemas
from beanie.platform.introspection._inspector import inspect_database
from beanie.platform.introspection._models import from_models
from beanie.platform.introspection._sampler import SampleOptions
from beanie.platform.introspection._sensitive_fields import (
    ReportFormat,
    render_report,
    sensitive_fields,
)
from beanie.platform.introspection._serialize import dumps
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.scenario


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


class ParityProduct(Document):
    sku: str
    price: float
    supplier_key: Sensitive[str]

    class Settings:
        name = "products"
        use_revision = True


async def test_cli_json_matches_python_api_field_for_field(tmp_path: Path):
    """CLI-45: `inspect`, `diff`, `sensitive`, and `compat check` CLI JSON
    outputs match their Python API equivalents field-for-field."""
    name = unique_database_name("scen_parity_api")
    sync_client = MongoClient(server_dsn())
    db = sync_client[name]
    try:
        db["products"].insert_many(
            [
                {
                    "_id": ObjectId(),
                    "sku": "SKU-1",
                    "price": 12.5,
                    "supplier_key": "sup-secret",
                    "revision_id": Binary.from_uuid(uuid.uuid4()),
                },
                {
                    "_id": ObjectId(),
                    "sku": "SKU-2",
                    "price": 25.0,
                    "supplier_key": "sup-secret-2",
                    "revision_id": Binary.from_uuid(uuid.uuid4()),
                },
            ]
        )

        mod_name = f"parity_mod_{uuid.uuid4().hex[:8]}"
        (tmp_path / f"{mod_name}.py").write_text(
            "from beanie import Document\n"
            "from beanie.fields import Sensitive\n\n"
            "class ParityProduct(Document):\n"
            "    sku: str\n"
            "    price: float\n"
            "    supplier_key: Sensitive[str]\n"
            "    class Settings:\n"
            '        name = "products"\n'
            "        use_revision = True\n",
            encoding="utf-8",
        )

        # Python API results
        async_client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
        try:
            api_schema = await inspect_database(
                async_client[name], options=SampleOptions(strategy="full")
            )
            api_compat = await compat.scan(async_client[name], [ParityProduct])
        finally:
            await async_client.close()

        api_inspect_json = json.loads(dumps(api_schema))
        api_diff_json = json.loads(
            diff_schemas(from_models([ParityProduct]), api_schema).to_json()
        )
        api_sensitive_json = json.loads(
            render_report(sensitive_fields([ParityProduct]), ReportFormat.JSON)
        )
        api_compat_json = json.loads(report_json(api_compat))

        def _run_cli() -> tuple[
            dict[str, Any], dict[str, Any], list[Any], dict[str, Any]
        ]:
            runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
            conn = [
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                name,
            ]
            with contextlib.chdir(tmp_path):
                r_insp = runner.invoke(
                    cli,
                    ["inspect", *conn, "--strategy", "full"],
                    catch_exceptions=False,
                )
                assert r_insp.exit_code == 0, r_insp.output

                r_diff = runner.invoke(
                    cli,
                    [
                        "diff",
                        *conn,
                        "--models",
                        mod_name,
                        "--strategy",
                        "full",
                        "--format",
                        "json",
                        "--fail-on",
                        "never",
                    ],
                    catch_exceptions=False,
                )
                assert r_diff.exit_code == 0, r_diff.output

                r_sens = runner.invoke(
                    cli,
                    ["sensitive", "--models", mod_name, "--format", "json"],
                    catch_exceptions=False,
                )
                assert r_sens.exit_code == 0, r_sens.output

                r_comp = runner.invoke(
                    cli,
                    [
                        "compat",
                        "check",
                        *conn,
                        "--models",
                        mod_name,
                        "--format",
                        "json",
                    ],
                    catch_exceptions=False,
                )
                assert r_comp.exit_code == 1, r_comp.output
                return (
                    json.loads(r_insp.stdout),
                    json.loads(r_diff.stdout),
                    json.loads(r_sens.stdout),
                    json.loads(r_comp.stdout),
                )

        cli_inspect, cli_diff, cli_sens, cli_compat = await asyncio.to_thread(
            _run_cli
        )

        # Compare modulo generated_at timestamp.
        cli_inspect.pop("generated_at", None)
        api_inspect_json.pop("generated_at", None)
        assert cli_inspect == api_inspect_json
        assert cli_diff == api_diff_json
        assert cli_sens == api_sensitive_json
        assert cli_compat == api_compat_json
    finally:
        sync_client.drop_database(name)
        sync_client.close()


def test_live_db_and_offline_schema_produce_byte_identical_outputs(
    tmp_path: Path,
):
    """CLI-46: Live DB and offline `--schema` produce byte-identical
    `generate models`, `generate app --dry-run`, and `diff --format json`."""
    name = unique_database_name("scen_parity_live_offline")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        db["orders"].create_index([("code", ASCENDING)], unique=True)
        db["orders"].insert_many(
            [
                {
                    "_id": ObjectId(),
                    "code": "A-1",
                    "total": 10.0,
                    "note": "hi",
                },
                {
                    "_id": ObjectId(),
                    "code": "A-2",
                    "total": 20.0,
                    "note": None,
                },
            ]
        )
        db["customers"].insert_many(
            [
                {"_id": ObjectId(), "name": "Alice", "vip": True},
                {"_id": ObjectId(), "name": "Bob"},
            ]
        )

        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        conn = [
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            name,
        ]
        schema_path = tmp_path / "saved.schema.json"

        # 1. Save schema offline.
        saved = runner.invoke(
            cli,
            [
                "inspect",
                *conn,
                "--strategy",
                "full",
                "--ignore-validator",
                "--out",
                str(schema_path),
            ],
            catch_exceptions=False,
        )
        assert saved.exit_code == 0, saved.output

        # 2. generate models --all --stdout: live vs --schema.
        live_models = runner.invoke(
            cli,
            [
                "generate",
                "models",
                *conn,
                "--strategy",
                "full",
                "--ignore-validator",
                "--all",
                "--stdout",
            ],
            catch_exceptions=False,
        )
        off_models = runner.invoke(
            cli,
            [
                "generate",
                "models",
                "--schema",
                str(schema_path),
                "--all",
                "--stdout",
            ],
            catch_exceptions=False,
        )
        assert live_models.exit_code == 0, live_models.output
        assert off_models.exit_code == 0, off_models.output
        assert live_models.stdout == off_models.stdout

        # 3. generate app --all --dry-run: live vs --schema.
        live_app = runner.invoke(
            cli,
            [
                "generate",
                "app",
                *conn,
                "--strategy",
                "full",
                "--ignore-validator",
                "--all",
                "--dry-run",
            ],
            catch_exceptions=False,
        )
        off_app = runner.invoke(
            cli,
            [
                "generate",
                "app",
                "--schema",
                str(schema_path),
                "--all",
                "--dry-run",
            ],
            catch_exceptions=False,
        )
        assert live_app.exit_code == 0, live_app.output
        assert off_app.exit_code == 0, off_app.output
        assert live_app.stdout == off_app.stdout

        # 4. diff --format json --fail-on never (both matching and drifting): live vs --schema.
        match_mod = f"match_mod_{uuid.uuid4().hex[:8]}"
        (tmp_path / f"{match_mod}.py").write_text(
            live_models.stdout, encoding="utf-8"
        )
        drift_mod = f"drift_mod_{uuid.uuid4().hex[:8]}"
        (tmp_path / f"{drift_mod}.py").write_text(
            "from beanie import Document\n\n"
            "class Orders(Document):\n"
            "    code: int\n"
            "    class Settings:\n"
            '        name = "orders"\n',
            encoding="utf-8",
        )
        with contextlib.chdir(tmp_path):
            for mod in (match_mod, drift_mod):
                live_diff = runner.invoke(
                    cli,
                    [
                        "diff",
                        *conn,
                        "--strategy",
                        "full",
                        "--ignore-validator",
                        "--models",
                        mod,
                        "--format",
                        "json",
                        "--fail-on",
                        "never",
                    ],
                    catch_exceptions=False,
                )
                off_diff = runner.invoke(
                    cli,
                    [
                        "diff",
                        "--schema",
                        str(schema_path),
                        "--models",
                        mod,
                        "--format",
                        "json",
                        "--fail-on",
                        "never",
                    ],
                    catch_exceptions=False,
                )
                assert live_diff.exit_code == 0, live_diff.output
                assert off_diff.exit_code == 0, off_diff.output
                assert live_diff.stdout == off_diff.stdout
    finally:
        client.drop_database(name)
        client.close()
