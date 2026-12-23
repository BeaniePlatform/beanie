"""End-to-end scenario tests for CLI introspection model features & strategies:
- CLI-16: Sensitive[T] reporting, codegen redaction, and role warning.
- CLI-18: 3-level polymorphic hierarchy inspect + diff + unknown discriminator.
- CLI-19: Link[ObjectId], Link[UUID], and BackLink inspect -> generate -> diff.
- CLI-20: Field(alias=...) and reserved/hyphenated MongoDB key codegen & diff.
- CLI-22: Indexes (compound, unique+sparse, TTL, BSON-date partial, text) and
  $jsonSchema validator inspect, generate, and diff drift detection.
- CLI-32: Inspect strategies (sample, head, recent, full --max-documents) and
  collection selection flags (--collection-prefix, --exclude, --exclude-prefix)."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import datetime as dt
import json
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from bson import ObjectId
from click.testing import CliRunner
from pydantic import Field
from pymongo import ASCENDING, DESCENDING, TEXT, MongoClient

from beanie import Document
from beanie.executors.cli import cli
from beanie.fields import BackLink, Link
from beanie.platform.introspection._infer import InferConfig
from beanie.platform.introspection._inspector import inspect_database
from beanie.platform.introspection._models import from_models
from beanie.platform.introspection._serialize import dumps
from tests.support.database import init, server_dsn, unique_database_name

pytestmark = pytest.mark.scenario


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


@pytest.fixture
def feature_db():
    name = unique_database_name("scen_feat")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        yield db
    finally:
        client.drop_database(name)
        client.close()


# --- Models for CLI-18 (polymorphic hierarchy) ---


class Vehicle(Document):
    brand: str

    class Settings:
        name = "vehicles"
        is_root = True
        class_key = "_class_id"


class Car(Vehicle):
    doors: int


class ElectricCar(Car):
    battery_kwh: int


# --- Models for CLI-19 (Links & BackLink) ---


class AuthorOid(Document):
    name: str
    books: BackLink[Book] = Field(
        default=None, json_schema_extra={"original_field": "author_oid"}
    )

    class Settings:
        name = "author_oid"


class AuthorUuid(Document):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, alias="_id")
    name: str

    class Settings:
        name = "author_uuid"


class Book(Document):
    title: str
    author_oid: Link[AuthorOid]
    author_uuid: Link[AuthorUuid]

    class Settings:
        name = "books"


AuthorOid.model_rebuild()


async def test_sensitive_reporting_codegen_and_role_warning(
    feature_db, tmp_path: Path
):
    """CLI-16: beanie sensitive, generate app/models sensitive handling, role create warning."""
    secret_ssn = "999-88-7777-DO-NOT-LEAK"
    secret_pw = "super-secret-hash-value"
    secret_key = "sk-live-secret-key-value"
    feature_db["accounts"].insert_many(
        [
            {
                "_id": ObjectId(),
                "email": "alice@example.com",
                "password_hash": secret_pw,
                "api_key": secret_key,
                "profile": {"ssn": secret_ssn, "city": "Austin"},
            },
            {
                "_id": ObjectId(),
                "email": "bob@example.com",
                "password_hash": secret_pw,
                "api_key": secret_key,
                "profile": {"ssn": secret_ssn, "city": "Denver"},
            },
        ]
    )

    # Save schema via inspect_database with sensitive_names configured.
    from pymongo import AsyncMongoClient

    async_client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    try:
        schema = await inspect_database(
            async_client[feature_db.name],
            config=InferConfig(sensitive_names=("ssn", "password", "api_key")),
        )
    finally:
        await async_client.close()

    schema_path = tmp_path / "accounts.schema.json"
    schema_path.write_text(dumps(schema), encoding="utf-8")

    mod_name = f"sensitive_mod_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{mod_name}.py").write_text(
        "from pydantic import BaseModel, Field\n"
        "from beanie import Document\n"
        "from beanie.fields import Sensitive\n\n"
        "class ProfilePart(BaseModel):\n"
        "    ssn: Sensitive[str]\n"
        "    city: str\n\n"
        "class Account(Document):\n"
        "    email: Sensitive[str]\n"
        "    profile: ProfilePart\n"
        '    api_key: Sensitive[str] = Field(title="key")\n'
        "    class Settings:\n"
        '        name = "accounts"\n',
        encoding="utf-8",
    )

    def _run_cli_checks() -> None:
        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        with contextlib.chdir(tmp_path):
            # 1. beanie sensitive --models <mod> --format json (no DB needed).
            sens = runner.invoke(
                cli,
                ["sensitive", "--models", mod_name, "--format", "json"],
                catch_exceptions=False,
            )
            assert sens.exit_code == 0, sens.output
            rows = json.loads(sens.stdout)
            by_field = {r["field"]: r for r in rows}
            assert "email" in by_field
            assert "profile.ssn" in by_field
            assert "api_key" in by_field
            assert by_field["api_key"]["label"] == "key"
            assert "encrypted" in by_field["email"]
            assert secret_ssn not in sens.stdout

            # 2. generate app & generate models from saved schema.
            app_dir = tmp_path / "sens_app"
            gen_app = runner.invoke(
                cli,
                [
                    "generate",
                    "app",
                    "--schema",
                    str(schema_path),
                    "--all",
                    "--out",
                    str(app_dir),
                ],
                catch_exceptions=False,
            )
            assert gen_app.exit_code == 0, gen_app.output
            admin_src = (app_dir / "admin.py").read_text(encoding="utf-8")
            models_src = (app_dir / "models.py").read_text(encoding="utf-8")
            for forbidden in ("password_hash", "api_key", "ssn"):
                assert forbidden not in admin_src
            for secret_val in (secret_ssn, secret_pw, secret_key):
                assert secret_val not in models_src
                assert secret_val not in admin_src

            gen_models = runner.invoke(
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
            assert gen_models.exit_code == 0, gen_models.output
            assert "# looks sensitive:" in gen_models.stdout
            for secret_val in (secret_ssn, secret_pw, secret_key):
                assert secret_val not in gen_models.stdout

            # 3. beanie admin role create ... --models <mod> prints Warning:.
            role_res = runner.invoke(
                cli,
                [
                    "admin",
                    "--connection-string-env",
                    "SHOP_URI",
                    "--database",
                    feature_db.name,
                    "role",
                    "create",
                    "analyst",
                    "--mode",
                    "read-only",
                    "--collections",
                    "all",
                    "--models",
                    mod_name,
                ],
                catch_exceptions=False,
            )
            assert role_res.exit_code == 0, role_res.output
            combined = role_res.stdout + role_res.stderr
            assert "Warning:" in combined
            assert "accounts" in combined

    await asyncio.to_thread(_run_cli_checks)


async def test_polymorphic_hierarchy_inspect_and_diff(tmp_path: Path):
    """CLI-18: 3-level polymorphic hierarchy inspect, diff, and unknown _class_id."""
    async with init(Vehicle, Car, ElectricCar) as db:
        for i in range(20):
            await Vehicle(brand=f"V-{i}").insert()
            await Car(brand=f"C-{i}", doors=4).insert()
            await ElectricCar(
                brand=f"E-{i}", doors=4, battery_kwh=75 + i
            ).insert()

        db_name = db.database.name
        mod_name = f"poly_mod_{uuid.uuid4().hex[:8]}"
        (tmp_path / f"{mod_name}.py").write_text(
            "from beanie import Document\n\n"
            "class Vehicle(Document):\n"
            "    brand: str\n"
            "    class Settings:\n"
            '        name = "vehicles"\n'
            "        is_root = True\n"
            '        class_key = "_class_id"\n\n'
            "class Car(Vehicle):\n"
            "    doors: int\n\n"
            "class ElectricCar(Car):\n"
            "    battery_kwh: int\n",
            encoding="utf-8",
        )

        def _run_cli_checks() -> None:
            runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
            # 1. Inspect -> detects discriminator on _class_id with all 3 values.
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
            col = ir["collections"][0]
            disc = col["discriminator"]
            assert disc is not None
            assert disc["field"] == "_class_id"
            assert set(disc["values"]) == {
                "Vehicle",
                "Vehicle.Car",
                "Vehicle.Car.ElectricCar",
            }

            with contextlib.chdir(tmp_path):
                # 2. Diff -> exits 0 (child-only fields accepted as non-required).
                clean = runner.invoke(
                    cli,
                    [
                        "diff",
                        "--connection-string-env",
                        "SHOP_URI",
                        "--database",
                        db_name,
                        "--models",
                        mod_name,
                        "--strategy",
                        "full",
                    ],
                    catch_exceptions=False,
                )
                assert clean.exit_code == 0, clean.output
                assert "No differences found." in clean.stdout

        await asyncio.to_thread(_run_cli_checks)

        # 3. Insert raw doc with unknown _class_id -> enum_mismatch naming Vehicle.Boat.
        await db.database["vehicles"].insert_one(
            {
                "_id": ObjectId(),
                "brand": "Yacht",
                "_class_id": "Vehicle.Boat",
            }
        )

        def _run_drift_check() -> None:
            runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
            with contextlib.chdir(tmp_path):
                drift = runner.invoke(
                    cli,
                    [
                        "diff",
                        "--connection-string-env",
                        "SHOP_URI",
                        "--database",
                        db_name,
                        "--models",
                        mod_name,
                        "--strategy",
                        "full",
                    ],
                    catch_exceptions=False,
                )
                assert drift.exit_code == 1
                assert "enum_mismatch" in drift.stdout
                assert "_class_id" in drift.stdout
                assert "Vehicle.Boat" in drift.stdout

        await asyncio.to_thread(_run_drift_check)


async def test_links_and_backlink_inspect_generate_and_diff(tmp_path: Path):
    """CLI-19: Link[AuthorOid], Link[AuthorUuid], BackLink[Book] inspect -> generate -> diff."""
    async with init(AuthorOid, AuthorUuid, Book) as db:
        a_oid = await AuthorOid(name="Alice").insert()
        a_uuid = await AuthorUuid(name="Bob").insert()
        await Book(
            title="Graph Theory", author_oid=a_oid, author_uuid=a_uuid
        ).insert()

        db_name = db.database.name
        mod_name = f"links_mod_{uuid.uuid4().hex[:8]}"
        (tmp_path / f"{mod_name}.py").write_text(
            "import uuid\n"
            "from pydantic import Field\n"
            "from beanie import Document\n"
            "from beanie.fields import BackLink, Link\n\n"
            "class AuthorOid(Document):\n"
            "    name: str\n"
            '    books: BackLink["Book"] = Field(\n'
            '        default=None, json_schema_extra={"original_field": "author_oid"}\n'
            "    )\n"
            "    class Settings:\n"
            '        name = "author_oid"\n\n'
            "class AuthorUuid(Document):\n"
            '    id: uuid.UUID = Field(default_factory=uuid.uuid4, alias="_id")\n'
            "    name: str\n"
            "    class Settings:\n"
            '        name = "author_uuid"\n\n'
            "class Book(Document):\n"
            "    title: str\n"
            "    author_oid: Link[AuthorOid]\n"
            "    author_uuid: Link[AuthorUuid]\n"
            "    class Settings:\n"
            '        name = "books"\n\n'
            "AuthorOid.model_rebuild()\n",
            encoding="utf-8",
        )

        def _run_cli_checks() -> None:
            runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
            schema_path = tmp_path / "links.schema.json"
            gen_path = tmp_path / "gen_links.py"

            # 1. Inspect -> records dbPointer with ref_collection.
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
                    "--out",
                    str(schema_path),
                ],
                catch_exceptions=False,
            )
            assert inspected.exit_code == 0, inspected.output
            ir = json.loads(schema_path.read_text(encoding="utf-8"))
            by_name = {c["name"]: c for c in ir["collections"]}
            book_fields = {
                f["name"]: f for f in by_name["books"]["root"]["fields"]
            }
            assert (
                book_fields["author_oid"]["types"][0]["bson_type"]
                == "dbPointer"
            )
            assert (
                book_fields["author_oid"]["hints"]["ref_collection"]
                == "author_oid"
            )
            assert (
                book_fields["author_uuid"]["types"][0]["bson_type"]
                == "dbPointer"
            )
            assert (
                book_fields["author_uuid"]["hints"]["ref_collection"]
                == "author_uuid"
            )

            # 2. Generate models -> emits Link["AuthorOid"] and Link["AuthorUuid"].
            generated = runner.invoke(
                cli,
                [
                    "generate",
                    "models",
                    "--schema",
                    str(schema_path),
                    "--all",
                    "--out",
                    str(gen_path),
                ],
                catch_exceptions=False,
            )
            assert generated.exit_code == 0, generated.output
            gen_src = gen_path.read_text(encoding="utf-8")
            ast.parse(gen_src)
            assert 'Link["AuthorOid"]' in gen_src
            assert 'Link["AuthorUuid"]' in gen_src

            # 3. Diff original models -> exits 0 (BackLink skipped, both Links match).
            with contextlib.chdir(tmp_path):
                diffed = runner.invoke(
                    cli,
                    [
                        "diff",
                        "--connection-string-env",
                        "SHOP_URI",
                        "--database",
                        db_name,
                        "--models",
                        mod_name,
                        "--strategy",
                        "full",
                    ],
                    catch_exceptions=False,
                )
                assert diffed.exit_code == 0, diffed.output
                assert "No differences found." in diffed.stdout

        await asyncio.to_thread(_run_cli_checks)


def test_aliases_and_reserved_keys_codegen_and_diff(
    feature_db, tmp_path: Path
):
    """CLI-20: reserved/hyphenated keys generate valid aliases; diff matches alias='w'."""
    feature_db["reserved_keys"].insert_one(
        {
            "_id": ObjectId(),
            "w": 42,
            "class": "gold",
            "from": "warehouse",
            "order-id": "ORD-9",
            "Document": "manual",
        }
    )
    feature_db["aliased_items"].insert_one({"_id": ObjectId(), "w": 42})

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})

    # 1. Generate models for reserved_keys -> valid Python with Field(alias=...) and populate_by_name.
    generated = runner.invoke(
        cli,
        [
            "generate",
            "models",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            feature_db.name,
            "-c",
            "reserved_keys",
            "--stdout",
        ],
        catch_exceptions=False,
    )
    assert generated.exit_code == 0, generated.output
    src = generated.stdout
    ast.parse(src)
    assert 'class_: str = Field(alias="class")' in src
    assert 'from_: str = Field(alias="from")' in src
    assert 'order_id: str = Field(alias="order-id")' in src
    assert 'Document_: str = Field(alias="Document")' in src
    assert "populate_by_name=True" in src

    # 2. Diff Aliased(weight: int = Field(alias="w")) against aliased_items -> exit 0.
    mod_name = f"aliased_mod_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{mod_name}.py").write_text(
        "from pydantic import Field\n"
        "from beanie import Document\n\n"
        "class Aliased(Document):\n"
        '    weight: int = Field(alias="w")\n'
        "    class Settings:\n"
        '        name = "aliased_items"\n',
        encoding="utf-8",
    )
    with contextlib.chdir(tmp_path):
        diffed = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                feature_db.name,
                "--models",
                mod_name,
                "--strategy",
                "full",
            ],
            catch_exceptions=False,
        )
        assert diffed.exit_code == 0, diffed.output
        assert "No differences found." in diffed.stdout


def test_indexes_and_validator_inspect_generate_and_diff(
    feature_db, tmp_path: Path
):
    """CLI-22: compound, unique+sparse, TTL, BSON-date partial, text indexes & $jsonSchema validator."""
    validator = {
        "$jsonSchema": {
            "bsonType": "object",
            "required": ["kind", "summary", "created_at"],
            "properties": {
                "kind": {"bsonType": "string"},
                "summary": {"bsonType": "string"},
                "code": {"bsonType": "string"},
                "created_at": {"bsonType": "date"},
            },
        }
    }
    feature_db.create_collection("events", validator=validator)
    col = feature_db["events"]
    col.create_index(
        [("kind", ASCENDING), ("created_at", DESCENDING)], name="idx_kind_date"
    )
    col.create_index(
        [("code", ASCENDING)], unique=True, sparse=True, name="idx_code_uniq"
    )
    col.create_index(
        [("created_at", ASCENDING)],
        expireAfterSeconds=3600,
        name="idx_ttl",
    )
    col.create_index(
        [("kind", ASCENDING)],
        partialFilterExpression={
            "created_at": {"$gte": dt.datetime(2026, 1, 1, tzinfo=dt.UTC)}
        },
        name="idx_recent_partial",
    )
    col.create_index([("summary", TEXT)], name="idx_summary_text")
    col.insert_one(
        {
            "_id": ObjectId(),
            "kind": "deploy",
            "summary": "release v3",
            "code": "DEP-1",
            "created_at": dt.datetime(2026, 6, 1, tzinfo=dt.UTC),
        }
    )

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})

    # 1. Inspect default (source="validator") vs --ignore-validator (source="inferred").
    insp_val = runner.invoke(
        cli,
        [
            "inspect",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            feature_db.name,
            "-c",
            "events",
        ],
        catch_exceptions=False,
    )
    assert insp_val.exit_code == 0, insp_val.output
    assert (
        json.loads(insp_val.stdout)["collections"][0]["source"] == "validator"
    )

    insp_inf = runner.invoke(
        cli,
        [
            "inspect",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            feature_db.name,
            "-c",
            "events",
            "--ignore-validator",
        ],
        catch_exceptions=False,
    )
    assert insp_inf.exit_code == 0, insp_inf.output
    assert (
        json.loads(insp_inf.stdout)["collections"][0]["source"] == "inferred"
    )

    # 2. Generate models -c events -> emits IndexModel definitions + json_util.loads for date filter.
    mod_name = f"events_gen_{uuid.uuid4().hex[:8]}"
    gen_path = tmp_path / f"{mod_name}.py"
    generated = runner.invoke(
        cli,
        [
            "generate",
            "models",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            feature_db.name,
            "-c",
            "events",
            "--out",
            str(gen_path),
        ],
        catch_exceptions=False,
    )
    assert generated.exit_code == 0, generated.output
    gen_src = gen_path.read_text(encoding="utf-8")
    ast.parse(gen_src)
    assert "IndexModel(" in gen_src
    assert "json_util.loads(" in gen_src

    # 3. Diff matching, then mutate indexes & validator and verify all 4 drift kinds.
    with contextlib.chdir(tmp_path):
        clean = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                feature_db.name,
                "--models",
                mod_name,
            ],
            catch_exceptions=False,
        )
        assert clean.exit_code == 0, clean.output

        # Drop idx_ttl -> index_missing; alter idx_code_uniq (unique=False) -> index_changed;
        # add idx_extra -> index_unexpected; change validator -> validator_changed.
        col.drop_index("idx_ttl")
        col.drop_index("idx_code_uniq")
        col.create_index(
            [("code", ASCENDING)],
            unique=False,
            sparse=True,
            name="idx_code_uniq",
        )
        col.create_index([("summary", ASCENDING)], name="idx_extra")
        feature_db.command(
            "collMod",
            "events",
            validator={
                "$jsonSchema": {
                    "bsonType": "object",
                    "required": ["kind"],
                    "properties": {"kind": {"bsonType": "string"}},
                }
            },
        )

        # Enable manage_schema = True on generated model so validator_changed is checked.
        if "manage_schema" not in gen_src:
            gen_src = gen_src.replace(
                'name = "events"',
                'name = "events"\n        manage_schema = True',
                1,
            )
            mod_managed = f"events_managed_{uuid.uuid4().hex[:8]}"
            (tmp_path / f"{mod_managed}.py").write_text(
                gen_src, encoding="utf-8"
            )
        else:
            mod_managed = mod_name

        drifted = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                feature_db.name,
                "--models",
                mod_managed,
                "--format",
                "json",
                "--fail-on",
                "warning",
            ],
            catch_exceptions=False,
        )
        assert drifted.exit_code == 1
        items = json.loads(drifted.stdout)["items"]
        kinds = {i["kind"] for i in items}
        assert "index_missing" in kinds
        assert "index_changed" in kinds
        assert "index_unexpected" in kinds
        assert "validator_changed" in kinds


def test_inspect_strategies_and_collection_filters(feature_db):
    """CLI-32: sample, head, recent, full --max-documents, prefix and exclude filters."""
    for col_name in ("orders_a", "orders_b", "logs_1"):
        docs: list[dict[str, Any]] = []
        for i in range(1, 51):
            doc: dict[str, Any] = {"_id": i, "seq": i}
            if i <= 5:
                doc["early_only"] = True
            elif i > 45:
                doc["late_only"] = True
            docs.append(doc)
        feature_db[col_name].insert_many(docs)

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})

    def _inspect(*extra: str) -> dict[str, Any]:
        res = runner.invoke(
            cli,
            [
                "inspect",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                feature_db.name,
                *extra,
            ],
            catch_exceptions=False,
        )
        assert res.exit_code == 0, res.output
        return json.loads(res.stdout)

    # sample --sample 5
    ir_sample = _inspect(
        "-c", "orders_a", "--strategy", "sample", "--sample", "5"
    )
    assert ir_sample["collections"][0]["stats"]["sampled"] == 5
    assert ir_sample["collections"][0]["stats"]["strategy"] == "sample"

    # head --sample 5 -> only early docs (seq 1..5 -> sees early_only, not late_only)
    ir_head = _inspect("-c", "orders_a", "--strategy", "head", "--sample", "5")
    assert ir_head["collections"][0]["stats"]["sampled"] == 5
    assert ir_head["collections"][0]["stats"]["strategy"] == "head"
    head_fields = {
        f["name"] for f in ir_head["collections"][0]["root"]["fields"]
    }
    assert "early_only" in head_fields
    assert "late_only" not in head_fields

    # recent --sample 5 -> highest 5 _id (seq 46..50 -> sees late_only, not early_only)
    ir_recent = _inspect(
        "-c", "orders_a", "--strategy", "recent", "--sample", "5"
    )
    assert ir_recent["collections"][0]["stats"]["sampled"] == 5
    assert ir_recent["collections"][0]["stats"]["strategy"] == "recent"
    recent_fields = {
        f["name"] for f in ir_recent["collections"][0]["root"]["fields"]
    }
    assert "late_only" in recent_fields
    assert "early_only" not in recent_fields

    # full --max-documents 10 -> 10 sampled with truncation note
    ir_cap = _inspect(
        "-c", "orders_a", "--strategy", "full", "--max-documents", "10"
    )
    col_cap = ir_cap["collections"][0]
    assert col_cap["stats"]["sampled"] == 10
    assert any(
        "10" in n or "cap" in n.lower() or "max" in n.lower()
        for n in col_cap["notes"]
    )

    # --collection-prefix orders_ --exclude orders_b -> only orders_a
    ir_pref = _inspect(
        "--collection-prefix", "orders_", "--exclude", "orders_b"
    )
    assert [c["name"] for c in ir_pref["collections"]] == ["orders_a"]

    # --exclude-prefix logs_ -> orders_a, orders_b
    ir_excl = _inspect("--exclude-prefix", "logs_")
    assert sorted(c["name"] for c in ir_excl["collections"]) == [
        "orders_a",
        "orders_b",
    ]


# --- Models for list[BackLink[T]] & Sequence[BackLink[T]] diff test ---


class Publisher(Document):
    name: str
    tags: list[str]
    imprints: Sequence[str]
    editions: list[BackLink[Edition]] = Field(
        default_factory=list, json_schema_extra={"original_field": "publisher"}
    )
    optional_editions: list[BackLink[Edition]] | None = Field(
        default=None, json_schema_extra={"original_field": "publisher"}
    )

    class Settings:
        name = "publishers"


class Catalog(Document):
    name: str
    imprints: Sequence[str]
    archive: Sequence[BackLink[Edition]] = Field(
        default_factory=list, json_schema_extra={"original_field": "publisher"}
    )

    class Settings:
        name = "catalogs"


class Edition(Document):
    title: str
    publisher: Link[Publisher]

    class Settings:
        name = "editions"


Publisher.model_rebuild()
Catalog.model_rebuild()


async def test_list_and_sequence_backlinks_are_skipped_by_diff(tmp_path: Path):
    """from_models() and beanie diff skip list[BackLink[T]], Sequence[BackLink[T]],
    and list[BackLink[T]] | None while keeping regular list/Sequence fields."""
    expected = from_models([Publisher, Catalog, Edition])
    by_col = {col.name: col for col in expected.collections}
    pub_field_names = {f.name for f in by_col["publishers"].root.fields}
    assert {"name", "tags", "imprints"} <= pub_field_names
    assert "editions" not in pub_field_names
    assert "optional_editions" not in pub_field_names
    cat_field_names = {f.name for f in by_col["catalogs"].root.fields}
    assert {"name", "imprints"} <= cat_field_names
    assert "archive" not in cat_field_names

    async with init(Publisher, Edition) as db:
        pub = await Publisher(
            name="Acme Press",
            tags=["sci-fi"],
            imprints=["hardcover"],
        ).insert()
        await Edition(title="First Print", publisher=pub).insert()

        db_name = db.database.name
        mod_name = f"backlink_seq_mod_{uuid.uuid4().hex[:8]}"
        (tmp_path / f"{mod_name}.py").write_text(
            "from collections.abc import Sequence\n"
            "from pydantic import Field\n"
            "from beanie import Document\n"
            "from beanie.fields import BackLink, Link\n\n"
            "class Publisher(Document):\n"
            "    name: str\n"
            "    tags: list[str]\n"
            "    imprints: Sequence[str]\n"
            '    editions: list[BackLink["Edition"]] = Field(\n'
            '        default_factory=list, json_schema_extra={"original_field": "publisher"}\n'
            "    )\n"
            '    optional_editions: list[BackLink["Edition"]] | None = Field(\n'
            '        default=None, json_schema_extra={"original_field": "publisher"}\n'
            "    )\n"
            "    class Settings:\n"
            '        name = "publishers"\n\n'
            "class Edition(Document):\n"
            "    title: str\n"
            "    publisher: Link[Publisher]\n"
            "    class Settings:\n"
            '        name = "editions"\n\n'
            "Publisher.model_rebuild()\n",
            encoding="utf-8",
        )

        def _run_diff() -> None:
            runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
            with contextlib.chdir(tmp_path):
                diffed = runner.invoke(
                    cli,
                    [
                        "diff",
                        "--connection-string-env",
                        "SHOP_URI",
                        "--database",
                        db_name,
                        "--models",
                        mod_name,
                        "--strategy",
                        "full",
                        "--fail-on",
                        "warning",
                    ],
                    catch_exceptions=False,
                )
                assert diffed.exit_code == 0, diffed.output
                assert "No differences found." in diffed.stdout
                assert "field_missing" not in diffed.stdout

        await asyncio.to_thread(_run_diff)
