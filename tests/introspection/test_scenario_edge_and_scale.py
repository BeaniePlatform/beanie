"""End-to-end scenario tests for introspection edge & scale corners:
- CLI-48: Determinism and idempotency across inspect, generate models, generate
  app, and re-merge.
- CLI-49: Unicode collection names, Unicode field names, 10 KB strings, and
  non-ASCII enum values round-trip cleanly through inspect, generate, and diff.
- CLI-50: Inference bounds (dynamic map, depth > 8, > 500 fields, and
  --max-time-ms timeout via failCommand).
- CLI-51: Enum & discriminator thresholds (50 docs / 12 vals / <=40 chars vs
  13 vals / 49 docs / 41-char val, plus polymorphic discriminator docstring).
- CLI-54: Colliding & invalid Python identifier collection names (`order-items`,
  `order_items`, `2026_logs`, `orders.item` vs `orders_item`).
- CLI-59: `system.*` exclusion, time-series `metrics`, and `_beanie_admin`."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import datetime as dt
import json
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pytest
from bson import ObjectId
from click.testing import CliRunner
from pymongo import AsyncMongoClient, MongoClient

from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn, unique_database_name
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = pytest.mark.scenario


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


def _uri_with_app_name(app_name: str) -> str:
    parts = urlsplit(server_dsn())
    query = dict(parse_qsl(parts.query))
    query["appName"] = app_name
    return urlunsplit(parts._replace(path="", query=urlencode(query)))


def _inspect_generated_module_subprocess(
    module_dir: Path, module_name: str
) -> dict[str, Any]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    parts = [str(module_dir), str(REPOSITORY)]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = ":".join(parts)
    snippet = (
        f"import importlib, json; "
        f"from beanie import Document; "
        f"m = importlib.import_module({module_name!r}); "
        f"docs = [c for c in m.DOCUMENT_MODELS if isinstance(c, type) and issubclass(c, Document)]; "
        f"print(json.dumps({{'classes': [c.__name__ for c in docs], "
        f"'names': [c.Settings.name for c in docs]}}))"
    )
    done = subprocess.run(
        [sys.executable, "-c", snippet],
        cwd=module_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert done.returncode == 0, (
        f"stdout:\n{done.stdout}\nstderr:\n{done.stderr}"
    )
    return json.loads(done.stdout)


def test_inspect_generate_and_remerge_are_deterministic_and_idempotent(
    tmp_path: Path,
):
    """CLI-48: Repeated inspect, generate models, generate app, and re-merge
    produce byte-identical outputs with zero spurious edits."""
    name = unique_database_name("scen_edge_det")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        db["orders"].insert_one(
            {"_id": ObjectId(), "code": "O1", "total": 9.5}
        )
        db["customers"].insert_one({"_id": ObjectId(), "name": "Alice"})
        db["items"].insert_one({"_id": ObjectId(), "sku": "S1", "qty": 3})

        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        conn = ["--connection-string-env", "SHOP_URI", "--database", name]

        # 1. inspect twice -> identical JSON modulo generated_at.
        i1 = runner.invoke(
            cli,
            ["inspect", *conn, "--strategy", "full"],
            catch_exceptions=False,
        )
        i2 = runner.invoke(
            cli,
            ["inspect", *conn, "--strategy", "full"],
            catch_exceptions=False,
        )
        assert i1.exit_code == 0
        assert i2.exit_code == 0
        j1, j2 = json.loads(i1.stdout), json.loads(i2.stdout)
        j1.pop("generated_at", None)
        j2.pop("generated_at", None)
        assert j1 == j2

        # 2. generate models twice -> byte-identical.
        m1 = runner.invoke(
            cli,
            [
                "generate",
                "models",
                *conn,
                "--strategy",
                "full",
                "--all",
                "--stdout",
            ],
            catch_exceptions=False,
        )
        m2 = runner.invoke(
            cli,
            [
                "generate",
                "models",
                *conn,
                "--strategy",
                "full",
                "--all",
                "--stdout",
            ],
            catch_exceptions=False,
        )
        assert m1.exit_code == 0
        assert m2.exit_code == 0
        assert m1.stdout == m2.stdout

        # 3. generate app --dry-run twice -> byte-identical.
        a1 = runner.invoke(
            cli,
            [
                "generate",
                "app",
                *conn,
                "--strategy",
                "full",
                "--all",
                "--dry-run",
            ],
            catch_exceptions=False,
        )
        a2 = runner.invoke(
            cli,
            [
                "generate",
                "app",
                *conn,
                "--strategy",
                "full",
                "--all",
                "--dry-run",
            ],
            catch_exceptions=False,
        )
        assert a1.exit_code == 0
        assert a2.exit_code == 0
        assert a1.stdout == a2.stdout

        # 4. Write models.py once, re-run -> added nothing, byte-identical.
        models_file = tmp_path / "models.py"
        first = runner.invoke(
            cli,
            [
                "generate",
                "models",
                *conn,
                "--strategy",
                "full",
                "--all",
                "--out",
                str(models_file),
            ],
            catch_exceptions=False,
        )
        assert first.exit_code == 0, first.output
        before_bytes = models_file.read_bytes()

        second = runner.invoke(
            cli,
            [
                "generate",
                "models",
                *conn,
                "--strategy",
                "full",
                "--all",
                "--out",
                str(models_file),
            ],
            catch_exceptions=False,
        )
        assert second.exit_code == 0, second.output
        assert "added nothing" in second.output.lower()
        assert models_file.read_bytes() == before_bytes
    finally:
        client.drop_database(name)
        client.close()


def test_unicode_names_long_strings_and_non_ascii_enums_roundtrip(
    tmp_path: Path,
):
    """CLI-49: Unicode collection/field names, 10 KB strings, and non-ASCII
    enums parse, import, and diff cleanly."""
    name = unique_database_name("scen_edge_unicode")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        long_blob = "é" * 10_240
        db["données_2026"].insert_many(
            [
                {
                    "_id": ObjectId(),
                    "prénom": f"User-{i}",
                    "日本語": i,
                    "payload": long_blob,
                    "état": "réussi" if i % 2 == 0 else "échoué",
                }
                for i in range(60)
            ]
        )
        db["café-orders"].insert_one(
            {"_id": ObjectId(), "prénom": "Chloé", "total": 4.5}
        )

        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        conn = ["--connection-string-env", "SHOP_URI", "--database", name]
        schema_path = tmp_path / "unicode.schema.json"
        mod_name = f"uni_mod_{uuid.uuid4().hex[:8]}"
        mod_path = tmp_path / f"{mod_name}.py"
        app_dir = tmp_path / "uni_app"

        # 1. Inspect -> valid UTF-8 schema.
        insp = runner.invoke(
            cli,
            [
                "inspect",
                *conn,
                "--strategy",
                "full",
                "--out",
                str(schema_path),
            ],
            catch_exceptions=False,
        )
        assert insp.exit_code == 0, insp.output

        # 2. Generate models with --enums.
        gen_m = runner.invoke(
            cli,
            [
                "generate",
                "models",
                "--schema",
                str(schema_path),
                "--all",
                "--enums",
                "--out",
                str(mod_path),
            ],
            catch_exceptions=False,
        )
        assert gen_m.exit_code == 0, gen_m.output
        src = mod_path.read_text(encoding="utf-8")
        ast.parse(src)
        assert "réussi" in src
        assert "échoué" in src
        assert long_blob not in src

        # 3. Generate app with --enums -> all 3 files parse cleanly.
        gen_a = runner.invoke(
            cli,
            [
                "generate",
                "app",
                "--schema",
                str(schema_path),
                "--all",
                "--enums",
                "--out",
                str(app_dir),
            ],
            catch_exceptions=False,
        )
        assert gen_a.exit_code == 0, gen_a.output
        for fname in ("models.py", "admin.py", "app.py"):
            ast.parse((app_dir / fname).read_text(encoding="utf-8"))

        # 4. Diff generated models against live DB -> exit 0.
        with contextlib.chdir(tmp_path):
            diffed = runner.invoke(
                cli,
                ["diff", *conn, "--models", mod_name, "--strategy", "full"],
                catch_exceptions=False,
            )
        assert diffed.exit_code == 0, diffed.output
        assert "No differences found." in diffed.stdout
    finally:
        client.drop_database(name)
        client.close()


async def test_inference_bounds_map_depth_width_and_timeout(tmp_path: Path):
    """CLI-50: Dynamic map (>50 varying keys), depth > 8 truncation, > 500
    top-level fields cap, and --max-time-ms timeout via failCommand."""
    name = unique_database_name("scen_edge_bounds")
    sync_client = MongoClient(server_dsn())
    db = sync_client[name]
    try:
        # 1. Dynamic map with 60 varying keys (low presence per key).
        db["dyn_map"].insert_many(
            [{"_id": ObjectId(), "metrics": {f"k_{i}": i}} for i in range(60)]
        )

        # 2. Nested 10 levels deep (> max_depth=8).
        deep: dict[str, Any] = {"leaf": "bottom"}
        for level in range(10):
            deep = {f"lvl_{level}": deep}
        db["deep_col"].insert_one({"_id": ObjectId(), "root_obj": deep})

        # 3. 550 top-level fields (> max_fields_per_object=500).
        wide_doc: dict[str, Any] = {"_id": ObjectId()}
        for i in range(550):
            wide_doc[f"f_{i:04d}"] = i
        db["wide_col"].insert_one(wide_doc)

        # 4. Collection for timeout test.
        db["slow_col"].insert_many(
            [{"_id": ObjectId(), "n": i} for i in range(5)]
        )

        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        conn = ["--connection-string-env", "SHOP_URI", "--database", name]

        # Inspect dyn_map, deep_col, wide_col.
        res = await asyncio.to_thread(
            runner.invoke,
            cli,
            [
                "inspect",
                *conn,
                "-c",
                "dyn_map",
                "-c",
                "deep_col",
                "-c",
                "wide_col",
                "--strategy",
                "full",
            ],
            catch_exceptions=False,
        )
        assert res.exit_code == 0, res.output
        by_name = {c["name"]: c for c in json.loads(res.stdout)["collections"]}

        # (1) dyn_map -> dynamic_keys on metrics.
        metrics_field = next(
            f
            for f in by_name["dyn_map"]["root"]["fields"]
            if f["name"] == "metrics"
        )
        assert metrics_field["types"][0]["dynamic_keys"] is not None

        # (2) deep_col -> depth truncation note.
        assert any("depth" in n.lower() for n in by_name["deep_col"]["notes"])

        # (3) wide_col -> capped at 500 fields with note.
        assert len(by_name["wide_col"]["root"]["fields"]) <= 500
        assert any(
            "500" in n or "field" in n.lower()
            for n in by_name["wide_col"]["notes"]
        )

        # (4) Timeout via failCommand (code 50 MaxTimeMSExpired) on find/getMore.
        app_name = unique_app_name()
        fp_client: AsyncMongoClient[Any] = AsyncMongoClient(
            server_dsn(), appName=app_name
        )
        try:
            async with failpoint(
                fp_client,
                data={
                    "failCommands": ["find"],
                    "errorCode": 50,
                    "errmsg": "operation exceeded time limit",
                },
            ):
                fp_uri = _uri_with_app_name(app_name)
                timed_out = await asyncio.to_thread(
                    runner.invoke,
                    cli,
                    [
                        "inspect",
                        "--connection-string",
                        fp_uri,
                        "--database",
                        name,
                        "-c",
                        "slow_col",
                        "--strategy",
                        "full",
                        "--max-time-ms",
                        "50",
                    ],
                    catch_exceptions=False,
                )
                assert timed_out.exit_code == 0, timed_out.output
                slow_col = json.loads(timed_out.stdout)["collections"][0]
                assert (
                    any(
                        "time" in n.lower() or "limit" in n.lower()
                        for n in slow_col["notes"]
                    )
                    or slow_col.get("error") is not None
                )
        finally:
            await fp_client.close()
    finally:
        sync_client.drop_database(name)
        sync_client.close()


def test_enum_and_discriminator_thresholds():
    """CLI-51: Only c_enum (50 docs, 12 vals <= 40 chars) generates an Enum;
    c_too_many (13 vals), c_too_few (49 docs), and c_too_long (41-char val)
    stay plain str; c_poly detects discriminator and documents it."""
    name = unique_database_name("scen_edge_enum_poly")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        db["c_enum"].insert_many(
            [{"_id": ObjectId(), "code": f"val_{i % 12}"} for i in range(50)]
        )
        db["c_too_many"].insert_many(
            [{"_id": ObjectId(), "code": f"val_{i % 13}"} for i in range(50)]
        )
        db["c_too_few"].insert_many(
            [{"_id": ObjectId(), "code": f"val_{i % 3}"} for i in range(49)]
        )
        db["c_too_long"].insert_many(
            [
                {
                    "_id": ObjectId(),
                    "code": ("x" * 41) if i == 0 else "short",
                }
                for i in range(50)
            ]
        )
        db["c_poly"].insert_many(
            [
                {
                    "_id": ObjectId(),
                    "kind": "book",
                    "pages": 100 + i,
                    "isbn": f"I-{i}",
                }
                for i in range(10)
            ]
            + [
                {
                    "_id": ObjectId(),
                    "kind": "video",
                    "duration_s": 60 + i,
                    "codec": "h264",
                }
                for i in range(10)
            ]
        )

        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        conn = ["--connection-string-env", "SHOP_URI", "--database", name]

        insp = runner.invoke(
            cli,
            ["inspect", *conn, "--strategy", "full"],
            catch_exceptions=False,
        )
        assert insp.exit_code == 0, insp.output
        by_name = {
            c["name"]: c for c in json.loads(insp.stdout)["collections"]
        }
        assert by_name["c_poly"]["discriminator"]["field"] == "kind"

        gen = runner.invoke(
            cli,
            [
                "generate",
                "models",
                *conn,
                "--strategy",
                "full",
                "--all",
                "--enums",
                "--stdout",
            ],
            catch_exceptions=False,
        )
        assert gen.exit_code == 0, gen.output
        tree = ast.parse(gen.stdout)
        enum_classes = [
            node.name
            for node in tree.body
            if isinstance(node, ast.ClassDef)
            and any(
                isinstance(b, ast.Attribute) and b.attr == "Enum"
                for b in node.bases
            )
        ]
        assert enum_classes == ["CEnumCode"]

        poly_cls = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "CPoly"
        )
        poly_doc = ast.get_docstring(poly_cls) or ""
        assert "kind" in poly_doc
    finally:
        client.drop_database(name)
        client.close()


def test_colliding_and_invalid_identifier_collection_names_import_cleanly(
    tmp_path: Path,
):
    """CLI-54: `order-items`, `order_items`, `2026_logs`, and `orders` (with
    nested `item`) alongside `orders_item` generate unique, importable classes
    preserving exact `Settings.name`."""
    name = unique_database_name("scen_edge_names")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        db["order-items"].insert_one({"_id": ObjectId(), "qty": 1})
        db["order_items"].insert_one({"_id": ObjectId(), "sku": "A"})
        db["2026_logs"].insert_one({"_id": ObjectId(), "msg": "ok"})
        db["orders"].insert_one(
            {"_id": ObjectId(), "item": {"name": "Bolt", "count": 2}}
        )
        db["orders_item"].insert_one({"_id": ObjectId(), "code": "OI-1"})

        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        conn = ["--connection-string-env", "SHOP_URI", "--database", name]
        models_file = tmp_path / "colliding_models.py"
        app_dir = tmp_path / "colliding_app"

        r1 = runner.invoke(
            cli,
            [
                "generate",
                "models",
                *conn,
                "--strategy",
                "full",
                "--all",
                "--out",
                str(models_file),
            ],
            catch_exceptions=False,
        )
        assert r1.exit_code == 0, r1.output

        r2 = runner.invoke(
            cli,
            [
                "generate",
                "app",
                *conn,
                "--strategy",
                "full",
                "--all",
                "--out",
                str(app_dir),
            ],
            catch_exceptions=False,
        )
        assert r2.exit_code == 0, r2.output
        for fname in ("models.py", "admin.py", "app.py"):
            ast.parse((app_dir / fname).read_text(encoding="utf-8"))

        loaded = _inspect_generated_module_subprocess(
            tmp_path, "colliding_models"
        )
        class_names = loaded["classes"]
        assert len(class_names) == len(set(class_names))
        assert set(loaded["names"]) == {
            "order-items",
            "order_items",
            "2026_logs",
            "orders",
            "orders_item",
        }
    finally:
        client.drop_database(name)
        client.close()


def test_system_timeseries_and_service_collections_handled_cleanly(
    tmp_path: Path,
):
    """CLI-59: `system.*` collections never appear; time-series `metrics` has
    `kind: 'timeseries'` and never crashes inspect/generate/diff; `_beanie_admin`
    is handled predictably."""
    name = unique_database_name("scen_edge_special")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        db["orders"].insert_one({"_id": ObjectId(), "code": "ORD-1"})
        db.create_collection("metrics", timeseries={"timeField": "ts"})
        db["metrics"].insert_one(
            {"ts": dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.UTC), "cpu": 0.42}
        )
        db[journal_collection("_beanie_admin")].insert_one(
            {
                "_id": ObjectId(),
                "security": False,
                "action": "insert",
                "at": dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.UTC),
            }
        )

        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        conn = ["--connection-string-env", "SHOP_URI", "--database", name]
        schema_path = tmp_path / "special.schema.json"

        # 1. Inspect -> no system.*, metrics has kind='timeseries'.
        insp = runner.invoke(
            cli,
            [
                "inspect",
                *conn,
                "--strategy",
                "full",
                "--out",
                str(schema_path),
            ],
            catch_exceptions=False,
        )
        assert insp.exit_code == 0, insp.output
        cols = json.loads(schema_path.read_text(encoding="utf-8"))[
            "collections"
        ]
        col_names = [c["name"] for c in cols]
        assert not any(n.startswith("system.") for n in col_names)
        by_name = {c["name"]: c for c in cols}
        assert by_name["metrics"]["kind"] == "timeseries"
        assert "orders" in by_name

        # 2. Generate models -> valid Python, no system.*, no crash.
        gen = runner.invoke(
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
        assert gen.exit_code == 0, gen.output
        ast.parse(gen.stdout)
        assert "system." not in gen.stdout

        # 3. Diff with --all-collections -> clean run, no system.*, no crash.
        mod_name = f"orders_only_{uuid.uuid4().hex[:8]}"
        (tmp_path / f"{mod_name}.py").write_text(
            "from beanie import Document\n\n"
            "class Orders(Document):\n"
            "    code: str\n"
            "    class Settings:\n"
            '        name = "orders"\n',
            encoding="utf-8",
        )
        with contextlib.chdir(tmp_path):
            diffed = runner.invoke(
                cli,
                [
                    "diff",
                    *conn,
                    "--models",
                    mod_name,
                    "--all-collections",
                    "--format",
                    "json",
                    "--fail-on",
                    "never",
                ],
                catch_exceptions=False,
            )
        assert diffed.exit_code == 0, diffed.output
        report = json.loads(diffed.stdout)
        assert not any(
            item["collection"].startswith("system.")
            for item in report["items"]
        )
    finally:
        client.drop_database(name)
        client.close()
