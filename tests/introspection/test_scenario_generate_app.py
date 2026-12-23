"""End-to-end scenario tests for `beanie generate app`:
seed a real MongoDB database -> run `beanie generate app` (base, standalone
`--mcp`, and standalone `--auth`) -> import the generated `models.py`,
`admin.py`, and `app.py` in a clean Python process -> start the FastAPI ASGI
app with real lifespan against MongoDB -> execute real Document queries, verify
`/admin/` serves the generated models & `ModelAdmin` registry, invoke a real
MCP tool on `mcp_toolbox`, and verify `/auth` + `/admin/` auth protection."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from bson import Binary, DBRef, Decimal128, ObjectId
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = pytest.mark.scenario


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


@pytest.fixture
def shop_db():
    name = unique_database_name("scen_gen_app")
    client = MongoClient(server_dsn())
    db = client[name]
    db["products"].insert_many(
        [
            {
                "_id": ObjectId(),
                "sku": f"SKU-{i}",
                "title": f"Widget {i}",
                "price": 9.99 + i,
                "active": True,
            }
            for i in range(4)
        ]
    )
    db["customers"].insert_many(
        [
            {
                "_id": ObjectId(),
                "name": "Alice",
                "email": "alice@example.com",
            }
        ]
    )
    try:
        yield db
    finally:
        client.drop_database(name)
        client.close()


def _run_in_generated_app(
    app_dir: Path, database_name: str, snippet: str
) -> dict[str, object]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    parts = [str(app_dir), str(REPOSITORY)]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = ":".join(parts)
    env["BEANIE_URI"] = _server_base_uri()
    env["BEANIE_DB"] = database_name
    done = subprocess.run(
        [sys.executable, "-c", snippet],
        cwd=app_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )
    assert done.returncode == 0, (
        f"stdout:\n{done.stdout}\nstderr:\n{done.stderr}"
    )
    return json.loads(done.stdout)


def test_generated_app_runs_queries_and_serves_admin_end_to_end(
    shop_db, tmp_path: Path
):
    out_dir = tmp_path / "shop_app"
    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    generated = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            shop_db.name,
            "--all",
            "--out",
            str(out_dir),
        ],
        catch_exceptions=False,
    )
    assert generated.exit_code == 0, generated.output

    snippet = """
import json
from starlette.testclient import TestClient
import admin
import app as app_mod
import models

application = app_mod.create_app()
admin_subapp = next(
    route.app for route in application.routes if getattr(route, "path", None) == "/admin"
)
admin_key = admin_subapp.state.admin.config.key

with TestClient(application, base_url="http://127.0.0.1") as client:
    health = client.get("/health")
    admin_health = client.get("/admin/health")
    admin_home = client.get(f"/admin/?key={admin_key}")

    async def _query():
        products = await models.Products.find_all().to_list()
        alice = await models.Customers.find_one(
            models.Customers.email == "alice@example.com"
        )
        return sorted(p.sku for p in products), alice.name if alice else None

    skus, alice_name = client.portal.call(_query)
    result = {
        "models": [c.__name__ for c in models.DOCUMENT_MODELS],
        "registry_models": sorted(c.__name__ for c in admin.ADMIN_REGISTRY),
        "health_status": health.status_code,
        "health_body": health.json(),
        "admin_health_status": admin_health.status_code,
        "admin_home_status": admin_home.status_code,
        "admin_has_products": "Products" in admin_home.text,
        "admin_has_customers": "Customers" in admin_home.text,
        "skus": skus,
        "alice_name": alice_name,
        "has_mcp": hasattr(application.state, "mcp_session"),
        "auth_me_status": client.get("/auth/me").status_code,
    }
print(json.dumps(result))
"""
    payload = _run_in_generated_app(out_dir, shop_db.name, snippet)
    assert payload["models"] == ["Customers", "Products"]
    assert payload["registry_models"] == ["Customers", "Products"]
    assert payload["health_status"] == 200
    assert payload["health_body"] == {"status": "ok"}
    assert payload["admin_health_status"] == 200
    assert payload["admin_home_status"] == 200
    assert payload["admin_has_products"] is True
    assert payload["admin_has_customers"] is True
    assert payload["skus"] == ["SKU-0", "SKU-1", "SKU-2", "SKU-3"]
    assert payload["alice_name"] == "Alice"
    assert payload["has_mcp"] is False
    assert payload["auth_me_status"] == 404


def test_generated_app_with_standalone_mcp_executes_real_tool(
    shop_db, tmp_path: Path
):
    out_dir = tmp_path / "mcp_shop_app"
    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    generated = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            shop_db.name,
            "--all",
            "--mcp",
            "--out",
            str(out_dir),
        ],
        catch_exceptions=False,
    )
    assert generated.exit_code == 0, generated.output

    snippet = """
import json
from starlette.testclient import TestClient
import app as app_mod

application = app_mod.create_app()
with TestClient(application, base_url="http://127.0.0.1") as client:
    assert client.get("/health").status_code == 200
    assert client.get("/admin/health").status_code == 200

    async def _call_mcp():
        return await application.state.mcp_toolbox.call("describe", {})

    described = client.portal.call(_call_mcp)
    result = {
        "mcp_session_open": application.state.mcp_session is not None,
        "describe_ok": described.get("ok"),
        "describe_text": json.dumps(described),
        "auth_me_status": client.get("/auth/me").status_code,
    }
print(json.dumps(result))
"""
    payload = _run_in_generated_app(out_dir, shop_db.name, snippet)
    assert payload["mcp_session_open"] is True
    assert payload["describe_ok"] is True
    assert "products" in str(payload["describe_text"])
    # Standalone --mcp must not mount /auth
    assert payload["auth_me_status"] == 404


def test_generated_app_with_standalone_auth_protects_routes(
    shop_db, tmp_path: Path
):
    out_dir = tmp_path / "auth_shop_app"
    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    generated = runner.invoke(
        cli,
        [
            "generate",
            "app",
            "--connection-string-env",
            "SHOP_URI",
            "--database",
            shop_db.name,
            "--all",
            "--auth",
            "--out",
            str(out_dir),
        ],
        catch_exceptions=False,
    )
    assert generated.exit_code == 0, generated.output

    snippet = """
import json
from starlette.testclient import TestClient
import app as app_mod

application = app_mod.create_app()
with TestClient(application, base_url="http://127.0.0.1") as client:
    health = client.get("/health")
    auth_me = client.get("/auth/me")
    unauth_admin = client.get("/admin/", follow_redirects=False)
    result = {
        "health_status": health.status_code,
        "auth_me_status": auth_me.status_code,
        "unauth_admin_status": unauth_admin.status_code,
        "has_mcp": hasattr(application.state, "mcp_session"),
    }
print(json.dumps(result))
"""
    payload = _run_in_generated_app(out_dir, shop_db.name, snippet)
    assert payload["health_status"] == 200
    assert payload["auth_me_status"] == 401
    assert payload["unauth_admin_status"] in (302, 303, 401, 403)
    # Standalone --auth must not open MCP session
    assert payload["has_mcp"] is False


def test_generated_app_with_combined_mcp_auth_and_enums(tmp_path: Path):
    """CLI-08: generate app --all --mcp --auth --enums works end-to-end."""
    name = unique_database_name("scen_gen_combined")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        db["orders"].insert_many(
            [
                {
                    "_id": ObjectId(),
                    "code": f"ORD-{i:03d}",
                    "status": "open" if i % 2 == 0 else "closed",
                    "total": 15.0 + i,
                }
                for i in range(60)
            ]
        )
        db["customers"].insert_one(
            {"_id": ObjectId(), "name": "Bob", "email": "bob@example.com"}
        )

        out_dir = tmp_path / "combined_app"
        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        generated = runner.invoke(
            cli,
            [
                "generate",
                "app",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                name,
                "--all",
                "--mcp",
                "--auth",
                "--enums",
                "--out",
                str(out_dir),
            ],
            catch_exceptions=False,
        )
        assert generated.exit_code == 0, generated.output

        snippet = """
import enum
import json
from starlette.testclient import TestClient
import admin
import app as app_mod
import models

application = app_mod.create_app()
with TestClient(application, base_url="http://127.0.0.1") as test_client:
    health = test_client.get("/health")
    auth_me = test_client.get("/auth/me")
    unauth_admin = test_client.get("/admin/", follow_redirects=False)

    async def _check():
        orders = await models.Orders.find_all().to_list()
        described = await application.state.mcp_toolbox.call("describe", {})
        return orders, described

    orders, described = test_client.portal.call(_check)
    result = {
        "health_status": health.status_code,
        "auth_me_status": auth_me.status_code,
        "unauth_admin_status": unauth_admin.status_code,
        "order_count": len(orders),
        "status_is_enum": all(isinstance(o.status, enum.Enum) for o in orders),
        "status_values": sorted({o.status.value for o in orders}),
        "mcp_session_open": application.state.mcp_session is not None,
        "describe_ok": described.get("ok"),
        "describe_text": json.dumps(described),
    }
print(json.dumps(result))
"""
        payload = _run_in_generated_app(out_dir, name, snippet)
        assert payload["health_status"] == 200
        assert payload["auth_me_status"] == 401
        assert payload["unauth_admin_status"] in (302, 303, 401, 403)
        assert payload["order_count"] == 60
        assert payload["status_is_enum"] is True
        assert payload["status_values"] == ["closed", "open"]
        assert payload["mcp_session_open"] is True
        assert payload["describe_ok"] is True
        assert "orders" in str(payload["describe_text"])
    finally:
        client.drop_database(name)
        client.close()


def test_generated_app_with_uuid_id_and_rich_bson_types_end_to_end(
    tmp_path: Path,
):
    """CLI-23: generate app on UUID _id (subtype 4) + Decimal128 + datetime +
    Optional + DBRef + nested object -> imports cleanly, init_beanie succeeds,
    find_all() deserializes every row, and /admin/ renders all collections."""
    name = unique_database_name("scen_gen_app_uuid")
    client = MongoClient(server_dsn())
    db = client[name]
    try:
        target_oid = ObjectId()
        u1 = uuid.uuid4()
        u2 = uuid.uuid4()
        db["targets"].insert_one(
            {"_id": target_oid, "title": "Primary Target"}
        )
        db["uuid_records"].insert_many(
            [
                {
                    "_id": Binary.from_uuid(u1),
                    "amount": Decimal128("19.95"),
                    "created_at": dt.datetime(
                        2026, 6, 1, 12, 0, tzinfo=dt.UTC
                    ),
                    "note": "first",
                    "owner": {"name": "Alice", "tier": 2},
                    "target_ref": DBRef("targets", target_oid),
                },
                {
                    "_id": Binary.from_uuid(u2),
                    "amount": Decimal128("42.50"),
                    "created_at": dt.datetime(
                        2026, 6, 2, 12, 0, tzinfo=dt.UTC
                    ),
                    "note": None,
                    "owner": {"name": "Bob", "tier": 1},
                    "target_ref": DBRef("targets", target_oid),
                },
            ]
        )

        out_dir = tmp_path / "uuid_rich_app"
        runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
        generated = runner.invoke(
            cli,
            [
                "generate",
                "app",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                name,
                "--all",
                "--out",
                str(out_dir),
            ],
            catch_exceptions=False,
        )
        assert generated.exit_code == 0, generated.output

        models_src = (out_dir / "models.py").read_text(encoding="utf-8")
        assert (
            'id: _uuid.UUID | None = Field(default=None, alias="_id")'
            in models_src
        )
        assert "_uuid.UUID | BsonBinary | None" not in models_src

        snippet = """
import datetime as dt
import decimal
import json
import uuid
from starlette.testclient import TestClient
import admin
import app as app_mod
import models

application = app_mod.create_app()
admin_subapp = next(
    route.app for route in application.routes if getattr(route, "path", None) == "/admin"
)
key = admin_subapp.state.admin.config.key
with TestClient(application, base_url="http://127.0.0.1") as test_client:
    health = test_client.get("/health")
    admin_index = test_client.get(f"/admin/?key={key}")
    uuid_list = test_client.get(f"/admin/c/uuid_records?key={key}")
    targets_list = test_client.get(f"/admin/c/targets?key={key}")

    async def _check():
        all_rows = {}
        for model in models.DOCUMENT_MODELS:
            all_rows[model.__name__] = await model.find_all().to_list()
        records = all_rows["UuidRecords"]
        ref_ids = [str(r.target_ref.ref.id) for r in records]
        fetched_titles = []
        for r in records:
            target = await r.target_ref.fetch()
            fetched_titles.append(target.title)

        # Insert & reload a new UuidRecords instance via the generated model.
        new_id = uuid.uuid4()
        created = models.UuidRecords(
            id=new_id,
            amount=decimal.Decimal("7.25"),
            created_at=dt.datetime(2026, 6, 3, 12, 0, tzinfo=dt.UTC),
            note="inserted",
            owner=models.UuidRecordsOwner(name="Cara", tier=3),
            target_ref=all_rows["Targets"][0],
        )
        await created.insert()
        reloaded = await models.UuidRecords.get(new_id)
        return all_rows, ref_ids, fetched_titles, reloaded, new_id

    rows, ref_ids, fetched_titles, reloaded, new_id = test_client.portal.call(_check)
    records = rows["UuidRecords"]
    targets = rows["Targets"]
    result = {
        "health_status": health.status_code,
        "admin_index_status": admin_index.status_code,
        "admin_index_body": admin_index.text,
        "uuid_list_status": uuid_list.status_code,
        "targets_list_status": targets_list.status_code,
        "target_count": len(targets),
        "record_count": len(records),
        "ids_are_uuid": all(isinstance(r.id, uuid.UUID) for r in records),
        "id_strings": sorted(str(r.id) for r in records),
        "amounts": sorted(str(r.amount) for r in records),
        "amounts_are_decimal": all(isinstance(r.amount, decimal.Decimal) for r in records),
        "dates_are_datetime": all(isinstance(r.created_at, dt.datetime) for r in records),
        "notes": sorted(r.note or "" for r in records),
        "owners": sorted(r.owner.name for r in records),
        "ref_ids": ref_ids,
        "fetched_titles": fetched_titles,
        "reloaded_id": str(reloaded.id) if reloaded is not None else None,
        "expected_new_id": str(new_id),
        "reloaded_note": reloaded.note if reloaded is not None else None,
    }
print(json.dumps(result))
"""
        payload = _run_in_generated_app(out_dir, name, snippet)
        assert payload["health_status"] == 200
        assert payload["admin_index_status"] == 200
        assert "UuidRecords" in str(payload["admin_index_body"])
        assert "Targets" in str(payload["admin_index_body"])
        assert payload["uuid_list_status"] == 200
        assert payload["targets_list_status"] == 200
        assert payload["target_count"] == 1
        assert payload["record_count"] == 2
        assert payload["ids_are_uuid"] is True
        assert payload["id_strings"] == sorted([str(u1), str(u2)])
        assert payload["amounts"] == ["19.95", "42.50"]
        assert payload["amounts_are_decimal"] is True
        assert payload["dates_are_datetime"] is True
        assert payload["notes"] == ["", "first"]
        assert payload["owners"] == ["Alice", "Bob"]
        assert payload["ref_ids"] == [str(target_oid), str(target_oid)]
        assert payload["fetched_titles"] == [
            "Primary Target",
            "Primary Target",
        ]
        assert payload["reloaded_id"] == payload["expected_new_id"]
        assert payload["reloaded_note"] == "inserted"
    finally:
        client.drop_database(name)
        client.close()
