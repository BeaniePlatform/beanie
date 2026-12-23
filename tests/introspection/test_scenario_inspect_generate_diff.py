"""End-to-end scenario test for docs/odm/inspect-generate-diff.md:
seed a real MongoDB database -> `beanie inspect` to a schema file ->
`beanie generate` models offline -> `beanie diff` passes with exit code 0 ->
introduce data drift -> `beanie diff` detects drift and returns exit code 1."""

import contextlib
import json
import uuid
from urllib.parse import urlsplit, urlunsplit

import pytest
from bson import ObjectId
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.scenario


def server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


@pytest.fixture
def shop_db():
    name = unique_database_name("scen_igd")
    client = MongoClient(server_dsn())
    db = client[name]
    db["products"].insert_many(
        [
            {
                "_id": ObjectId(),
                "sku": f"SKU-{i}",
                "price": 10.5 + i,
                "active": True,
            }
            for i in range(6)
        ]
    )
    try:
        yield db
    finally:
        client.drop_database(name)
        client.close()


def test_inspect_generate_and_diff_lifecycle(shop_db, tmp_path):
    env = {"SHOP_URI": server_base_uri()}
    runner = CliRunner(env=env)
    schema_path = tmp_path / "shop.schema.json"
    module_name = f"shop_models_{uuid.uuid4().hex[:8]}"
    models_path = tmp_path / f"{module_name}.py"

    # 1. Inspect the live database and save the schema to disk.
    inspected = runner.invoke(
        cli,
        [
            "inspect",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            shop_db.name,
            "--strategy",
            "full",
            "--out",
            str(schema_path),
        ],
        catch_exceptions=False,
    )
    assert inspected.exit_code == 0, inspected.output
    assert schema_path.is_file()
    saved = json.loads(schema_path.read_text(encoding="utf-8"))
    assert saved["database"] == shop_db.name
    assert [c["name"] for c in saved["collections"]] == ["products"]

    # 2. Generate Beanie Document models offline from the saved schema.
    offline = CliRunner(env={"BEANIE_URI": ""})
    generated = offline.invoke(
        cli,
        [
            "generate",
            "models",
            "--schema",
            str(schema_path),
            "--all",
            "--out",
            str(models_path),
        ],
        catch_exceptions=False,
    )
    assert generated.exit_code == 0, generated.output
    source = models_path.read_text(encoding="utf-8")
    assert "class Products(Document):" in source

    with contextlib.chdir(tmp_path):
        # 3. Diff the generated models against the live database: exit 0.
        clean = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                shop_db.name,
                "--models",
                module_name,
                "--strategy",
                "full",
            ],
            catch_exceptions=False,
        )
        assert clean.exit_code == 0, clean.output
        assert "No differences found." in clean.stdout

        # 4. Introduce a warning-level drift (unexpected field):
        # default (--fail-on error) exits 0, --fail-on warning exits 1.
        shop_db["products"].insert_one(
            {
                "_id": ObjectId(),
                "sku": "SKU-EXTRA",
                "price": 19.99,
                "active": False,
                "promo_code": "SUMMER",
            }
        )
        warn_default = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                shop_db.name,
                "--models",
                module_name,
                "--strategy",
                "full",
            ],
            catch_exceptions=False,
        )
        assert warn_default.exit_code == 0, warn_default.output
        assert "field_unexpected" in warn_default.stdout
        assert "promo_code" in warn_default.stdout

        warn_strict = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                shop_db.name,
                "--models",
                module_name,
                "--strategy",
                "full",
                "--fail-on",
                "warning",
            ],
            catch_exceptions=False,
        )
        assert warn_strict.exit_code == 1
        assert "field_unexpected" in warn_strict.stdout

        # 5. Introduce an error-level drift (wrong type for price):
        # default (--fail-on error) exits 1; JSON report lists summary and items.
        shop_db["products"].insert_one(
            {
                "_id": ObjectId(),
                "sku": "SKU-BROKEN",
                "price": "not-a-number",
                "active": True,
            }
        )
        errored = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                shop_db.name,
                "--models",
                module_name,
                "--strategy",
                "full",
            ],
            catch_exceptions=False,
        )
        assert errored.exit_code == 1
        assert "type_mismatch" in errored.stdout
        assert "price" in errored.stdout

        json_out = runner.invoke(
            cli,
            [
                "diff",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                shop_db.name,
                "--models",
                module_name,
                "--strategy",
                "full",
                "--format",
                "json",
                "--fail-on",
                "never",
            ],
            catch_exceptions=False,
        )
        assert json_out.exit_code == 0, json_out.output
        payload = json.loads(json_out.stdout)
        assert payload["summary"]["error"] >= 1
        assert payload["summary"]["warning"] >= 1
        kinds = {(i["path"], i["kind"]) for i in payload["items"]}
        assert ("price", "type_mismatch") in kinds
        assert ("promo_code", "field_unexpected") in kinds
