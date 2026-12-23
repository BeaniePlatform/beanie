"""End-to-end scenario tests for CLI introspection data & type matrix:
- CLI-13: Non-ObjectId _id (UUID, int, str including 24-hex) + id_type_mismatch.
- CLI-14: Rich BSON types (Decimal128, UTC/naive datetime, UUID, enum, bool,
  float, list[str], dynamic dict[str, int], nested object).
- CLI-15: keep_nulls=True vs keep_nulls=False and required field null/missing.
- CLI-55: Mixed union types, empty arrays, and heterogeneous arrays."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from bson import Binary, Decimal128, ObjectId
from click.testing import CliRunner
from pymongo import MongoClient

from beanie import Document
from beanie.executors.cli import cli
from tests.support.database import init, server_dsn, unique_database_name

pytestmark = pytest.mark.scenario


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


def _fields_by_name(collection: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["name"]: f for f in collection["root"]["fields"]}


@pytest.fixture
def type_db():
    name = unique_database_name("scen_types")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        yield db
    finally:
        client.drop_database(name)
        client.close()


class KeepNote(Document):
    note: str | None = None

    class Settings:
        name = "keep_notes"
        keep_nulls = True


class DropNote(Document):
    note: str | None = None

    class Settings:
        name = "drop_notes"
        keep_nulls = False


class RequiredTitle(Document):
    title: str

    class Settings:
        name = "required_titles"


def test_non_objectid_ids_roundtrip_and_mismatch(type_db, tmp_path: Path):
    """CLI-13: UUID, int, and str _id inspect -> generate -> diff -> mismatch."""
    type_db["uuid_docs"].insert_many(
        [
            {"_id": Binary.from_uuid(uuid.uuid4()), "label": "u1"},
            {"_id": Binary.from_uuid(uuid.uuid4()), "label": "u2"},
        ]
    )
    type_db["int_docs"].insert_many(
        [
            {"_id": 1, "label": "i1"},
            {"_id": 2, "label": "i2"},
        ]
    )
    type_db["str_docs"].insert_many(
        [
            {"_id": "alpha", "label": "s1"},
            {"_id": "507f1f77bcf86cd799439011", "label": "s2"},
        ]
    )

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    schema_path = tmp_path / "ids.schema.json"
    mod_name = f"id_models_{uuid.uuid4().hex[:8]}"
    mod_path = tmp_path / f"{mod_name}.py"

    # 1. Inspect -> records binData(4), int, string in id_type.
    inspected = runner.invoke(
        cli,
        [
            "inspect",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            type_db.name,
            "--strategy",
            "full",
            "--out",
            str(schema_path),
        ],
        catch_exceptions=False,
    )
    assert inspected.exit_code == 0, inspected.output
    ir = json.loads(schema_path.read_text(encoding="utf-8"))
    by_name = {c["name"]: c for c in ir["collections"]}
    uuid_id = by_name["uuid_docs"]["id_type"][0]
    assert uuid_id["bson_type"] == "binData"
    assert uuid_id["subtype"] == 4
    assert by_name["int_docs"]["id_type"][0]["bson_type"] == "int"
    assert by_name["str_docs"]["id_type"][0]["bson_type"] == "string"

    # 2. Generate models offline from schema.
    generated = runner.invoke(
        cli,
        [
            "generate",
            "models",
            "--schema",
            str(schema_path),
            "--all",
            "--out",
            str(mod_path),
        ],
        catch_exceptions=False,
    )
    assert generated.exit_code == 0, generated.output
    src = mod_path.read_text(encoding="utf-8")
    ast.parse(src)
    assert 'id: _uuid.UUID | None = Field(default=None, alias="_id")' in src
    assert 'id: int | None = Field(default=None, alias="_id")' in src
    assert 'id: str | None = Field(default=None, alias="_id")' in src

    # 3. Diff generated models against live DB -> exit 0.
    with contextlib.chdir(tmp_path):
        clean = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                type_db.name,
                "--models",
                mod_name,
                "--strategy",
                "full",
            ],
            catch_exceptions=False,
        )
        assert clean.exit_code == 0, clean.output
        assert "No differences found." in clean.stdout

        # 4. Change int_docs model id: str and re-run diff -> id_type_mismatch.
        bad_mod_name = f"id_models_bad_{uuid.uuid4().hex[:8]}"
        bad_src = src.replace(
            'id: int | None = Field(default=None, alias="_id")',
            'id: str | None = Field(default=None, alias="_id")',
            1,
        )
        assert bad_src != src
        (tmp_path / f"{bad_mod_name}.py").write_text(bad_src, encoding="utf-8")

        mismatched = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                type_db.name,
                "--models",
                bad_mod_name,
                "--strategy",
                "full",
            ],
            catch_exceptions=False,
        )
        assert mismatched.exit_code == 1
        assert "id_type_mismatch" in mismatched.stdout
        assert "_id" in mismatched.stdout


def test_rich_bson_types_roundtrip(type_db, tmp_path: Path):
    """CLI-14: Decimal128, datetime, UUID, enum, bool, float, list, dynamic dict, nested."""
    docs = []
    for i in range(60):
        docs.append(
            {
                "_id": ObjectId(),
                "amount": Decimal128("19.95"),
                "at_utc": dt.datetime(2026, 1, 1, 10, 0, tzinfo=dt.UTC),
                "at_naive": dt.datetime(2026, 1, 1, 10, 0),
                "corr": Binary.from_uuid(uuid.uuid4()),
                "status": "open" if i % 2 == 0 else "closed",
                "active": i % 3 == 0,
                "ratio": 0.25 + (i * 0.1),
                "tags": ["finance", f"batch-{i % 4}"],
                "counts": {f"bucket_{i}": i + 1},
                "owner": {"name": f"Owner {i}", "tier": (i % 3) + 1},
            }
        )
    type_db["ledger"].insert_many(docs)

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    schema_path = tmp_path / "ledger.schema.json"
    mod_name = f"ledger_models_{uuid.uuid4().hex[:8]}"
    mod_path = tmp_path / f"{mod_name}.py"

    # 1. Inspect -> verifies inferred IR types.
    inspected = runner.invoke(
        cli,
        [
            "inspect",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            type_db.name,
            "--strategy",
            "full",
            "--out",
            str(schema_path),
        ],
        catch_exceptions=False,
    )
    assert inspected.exit_code == 0, inspected.output
    ir = json.loads(schema_path.read_text(encoding="utf-8"))
    fields = _fields_by_name(ir["collections"][0])
    assert fields["amount"]["types"][0]["bson_type"] == "decimal"
    assert fields["at_utc"]["types"][0]["bson_type"] == "date"
    assert fields["at_naive"]["types"][0]["bson_type"] == "date"
    assert fields["corr"]["types"][0]["bson_type"] == "binData"
    assert fields["corr"]["types"][0]["subtype"] == 4
    assert sorted(fields["status"]["hints"]["enum_values"]) == [
        "closed",
        "open",
    ]
    assert fields["active"]["types"][0]["bson_type"] == "bool"
    assert fields["ratio"]["types"][0]["bson_type"] == "double"
    assert fields["tags"]["types"][0]["kind"] == "array"
    assert fields["counts"]["types"][0]["dynamic_keys"] is not None
    assert fields["owner"]["types"][0]["kind"] == "object"

    # 2. Generate models --enums -> expected Python types & classes.
    generated = runner.invoke(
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
    assert generated.exit_code == 0, generated.output
    src = mod_path.read_text(encoding="utf-8")
    ast.parse(src)
    assert "DecimalAnnotation" in src
    assert "_datetime.datetime" in src
    assert "_uuid.UUID | BsonBinary" in src
    assert "class LedgerStatus(str, _enum.Enum):" in src
    assert "dict[str, int]" in src
    assert "class LedgerOwner(BaseModel):" in src

    # 3. Diff generated models against live DB -> exit 0.
    with contextlib.chdir(tmp_path):
        diffed = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                type_db.name,
                "--models",
                mod_name,
                "--strategy",
                "full",
            ],
            catch_exceptions=False,
        )
        assert diffed.exit_code == 0, diffed.output
        assert "No differences found." in diffed.stdout


async def test_keep_nulls_drop_nulls_and_required_missing(tmp_path: Path):
    """CLI-15: keep_nulls=True/False inspect, generate, and diff on required nulls."""
    async with init(KeepNote, DropNote, RequiredTitle) as db:
        k1 = KeepNote(note="hi")
        await k1.insert()
        k2 = KeepNote(note="hi")
        await k2.insert()
        k2.note = None
        await k2.save()

        d1 = DropNote(note="hi")
        await d1.insert()
        d2 = DropNote(note="hi")
        await d2.insert()
        d2.note = None
        await d2.save()

        await RequiredTitle(title="valid").insert()
        await db.database["required_titles"].insert_one(
            {"_id": ObjectId(), "title": None}
        )
        await db.database["required_titles"].insert_one({"_id": ObjectId()})

        db_name = db.database.name

        def _run_cli_checks() -> None:
            runner = CliRunner(env={"SHOP_URI": _server_base_uri()})

            # 1. Inspect -> keep_notes has nullable=True, drop_notes has presence < 1.0.
            inspected = runner.invoke(
                cli,
                [
                    "inspect",
                    "--connection-string-env",
                    "SHOP_URI",
                    "--database",
                    db_name,
                    "--strategy",
                    "full",
                ],
                catch_exceptions=False,
            )
            assert inspected.exit_code == 0, inspected.output
            ir = json.loads(inspected.stdout)
            by_name = {
                c["name"]: _fields_by_name(c) for c in ir["collections"]
            }
            assert by_name["keep_notes"]["note"]["nullable"] is True
            assert by_name["drop_notes"]["note"]["presence"] < 1.0

            # 2. Generate models --all --stdout -> note: str | None = None for both.
            generated = runner.invoke(
                cli,
                [
                    "generate",
                    "models",
                    "--connection-string-env",
                    "SHOP_URI",
                    "--database",
                    db_name,
                    "--all",
                    "--stdout",
                ],
                catch_exceptions=False,
            )
            assert generated.exit_code == 0, generated.output
            assert generated.stdout.count("note: str | None = None") == 2

            # 3. Diff against KeepNote/DropNote (0 errors) and RequiredTitle.
            ok_mod = f"nulls_ok_{uuid.uuid4().hex[:8]}"
            (tmp_path / f"{ok_mod}.py").write_text(
                "from beanie import Document\n\n"
                "class KeepNote(Document):\n"
                "    note: str | None = None\n"
                "    class Settings:\n"
                '        name = "keep_notes"\n'
                "        keep_nulls = True\n\n"
                "class DropNote(Document):\n"
                "    note: str | None = None\n"
                "    class Settings:\n"
                '        name = "drop_notes"\n'
                "        keep_nulls = False\n",
                encoding="utf-8",
            )
            req_mod = f"nulls_req_{uuid.uuid4().hex[:8]}"
            (tmp_path / f"{req_mod}.py").write_text(
                "from beanie import Document\n\n"
                "class RequiredTitle(Document):\n"
                "    title: str\n"
                "    class Settings:\n"
                '        name = "required_titles"\n',
                encoding="utf-8",
            )
            with contextlib.chdir(tmp_path):
                diff_ok = runner.invoke(
                    cli,
                    [
                        "diff",
                        "--connection-string-env",
                        "SHOP_URI",
                        "--database",
                        db_name,
                        "--models",
                        ok_mod,
                        "--strategy",
                        "full",
                    ],
                    catch_exceptions=False,
                )
                assert diff_ok.exit_code == 0, diff_ok.output

                diff_req = runner.invoke(
                    cli,
                    [
                        "diff",
                        "--connection-string-env",
                        "SHOP_URI",
                        "--database",
                        db_name,
                        "--models",
                        req_mod,
                        "--strategy",
                        "full",
                        "--format",
                        "json",
                    ],
                    catch_exceptions=False,
                )
                assert diff_req.exit_code == 1
                payload = json.loads(diff_req.stdout)
                kinds = {(i["path"], i["kind"]) for i in payload["items"]}
                assert ("title", "null_unexpected") in kinds
                assert ("title", "required_missing") in kinds

        await asyncio.to_thread(_run_cli_checks)


def test_mixed_union_empty_array_and_heterogeneous_array(
    type_db, tmp_path: Path
):
    """CLI-55: mixed union price, empty array tags, heterogeneous array payload."""
    type_db["mixed"].insert_many(
        [
            {
                "_id": ObjectId(),
                "price": 10,
                "tags": [],
                "payload": [1, "two", {"a": 3}],
            },
            {
                "_id": ObjectId(),
                "price": 12.5,
                "tags": [],
                "payload": [2, "three", {"a": 4}],
            },
            {
                "_id": ObjectId(),
                "price": "free",
                "tags": [],
                "payload": [3, "four", {"a": 5}],
            },
        ]
    )

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    schema_path = tmp_path / "mixed.schema.json"
    mod_name = f"mixed_models_{uuid.uuid4().hex[:8]}"
    mod_path = tmp_path / f"{mod_name}.py"

    # 1. Inspect -> union on price, empty array on tags, mixed array on payload.
    inspected = runner.invoke(
        cli,
        [
            "inspect",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            type_db.name,
            "--strategy",
            "full",
            "--out",
            str(schema_path),
        ],
        catch_exceptions=False,
    )
    assert inspected.exit_code == 0, inspected.output
    ir = json.loads(schema_path.read_text(encoding="utf-8"))
    fields = _fields_by_name(ir["collections"][0])
    assert len(fields["price"]["types"]) == 3
    assert fields["tags"]["types"][0]["kind"] == "array"
    assert fields["tags"]["types"][0]["items"] == []
    assert fields["payload"]["types"][0]["kind"] == "array"
    assert len(fields["payload"]["types"][0]["items"]) == 3

    # 2. Generate models -> valid Python with union, list[Any], heterogeneous list.
    generated = runner.invoke(
        cli,
        [
            "generate",
            "models",
            "--schema",
            str(schema_path),
            "--all",
            "--out",
            str(mod_path),
        ],
        catch_exceptions=False,
    )
    assert generated.exit_code == 0, generated.output
    src = mod_path.read_text(encoding="utf-8")
    ast.parse(src)
    assert "price: float | int | str" in src
    assert "# sample:" in src
    assert "tags: list[Any]" in src
    assert "list[int | str | MixedPayload]" in src or (
        "MixedPayload" in src and "payload: list[" in src
    )

    # 3. Diff generated models against live DB -> exit 0.
    with contextlib.chdir(tmp_path):
        diffed = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                type_db.name,
                "--models",
                mod_name,
                "--strategy",
                "full",
            ],
            catch_exceptions=False,
        )
        assert diffed.exit_code == 0, diffed.output
        assert "No differences found." in diffed.stdout
