"""Unit tests for app code generation (`beanie.platform.introspection._app_codegen`)
and `DOCUMENT_MODELS` emission in `_codegen.generate_source`."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from beanie import Document
from beanie._rights_patterns import Name
from beanie.exceptions import GenerationError
from beanie.platform.introspection import _app_codegen as app_codegen
from beanie.platform.introspection import _codegen as codegen
from beanie.platform.introspection._ir import (
    BsonType,
    CollectionSchema,
    DatabaseSchema,
    EnumType,
    FieldSchema,
    Hints,
    ObjectType,
    SampleStats,
    Scalar,
    ServerInfo,
)
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = pytest.mark.unit


def _sample_schema() -> DatabaseSchema:
    return DatabaseSchema(
        database="shop",
        generated_at="2026-12-17T00:00:00Z",
        server=ServerInfo(version="8.0.0", is_atlas=False, topology="single"),
        collections=(
            CollectionSchema(
                name="customers",
                kind="collection",
                source="inferred",
                id_type=(Scalar(BsonType.OBJECT_ID),),
                root=ObjectType(
                    fields=(
                        FieldSchema(
                            name="email",
                            types=(Scalar(BsonType.STRING),),
                            required=True,
                        ),
                        FieldSchema(
                            name="name",
                            types=(Scalar(BsonType.STRING),),
                            required=True,
                        ),
                        FieldSchema(
                            name="active",
                            types=(Scalar(BsonType.BOOL),),
                            required=True,
                        ),
                        FieldSchema(
                            name="address",
                            types=(
                                ObjectType(
                                    fields=(
                                        FieldSchema(
                                            name="city",
                                            types=(Scalar(BsonType.STRING),),
                                            required=True,
                                        ),
                                    )
                                ),
                            ),
                            required=False,
                        ),
                        FieldSchema(
                            name="password_hash",
                            types=(Scalar(BsonType.STRING),),
                            required=True,
                            hints=Hints(sensitive=True),
                        ),
                    )
                ),
                stats=SampleStats(
                    sampled=20, estimated_total=20, strategy="full"
                ),
            ),
            CollectionSchema(
                name="orders",
                kind="collection",
                source="inferred",
                id_type=(Scalar(BsonType.OBJECT_ID),),
                root=ObjectType(
                    fields=(
                        FieldSchema(
                            name="order-number",
                            types=(Scalar(BsonType.STRING),),
                            required=True,
                        ),
                        FieldSchema(
                            name="status",
                            types=(EnumType(("new", "paid")),),
                            required=True,
                            hints=Hints(enum_values=("new", "paid")),
                        ),
                        FieldSchema(
                            name="total",
                            types=(Scalar(BsonType.DOUBLE),),
                            required=True,
                        ),
                        FieldSchema(
                            name="shipped",
                            types=(Scalar(BsonType.BOOL),),
                            required=False,
                            presence=0.8,
                        ),
                    )
                ),
                stats=SampleStats(
                    sampled=100, estimated_total=100, strategy="full"
                ),
            ),
        ),
    )


def _exec_module(source: str, name: str) -> dict[str, Any]:
    namespace: dict[str, Any] = {"__name__": name}
    exec(compile(source, f"<{name}>", "exec"), namespace)
    return namespace


def _run_python_in_dir(folder: Path, code: str) -> dict[str, Any]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    parts = [str(folder), str(REPOSITORY)]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = ":".join(parts)
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=folder,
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


def _call_names(source: str) -> set[str]:
    """Return every called function/attribute name in `source` via AST."""
    tree = ast.parse(source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                names.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                names.add(node.func.attr)
    return names


def test_generate_source_emits_only_document_subclasses_in_document_models():
    source = codegen.generate_source(_sample_schema(), enums=True)
    ast.parse(source)
    ns = _exec_module(source, "gen_models_list")
    models = ns["DOCUMENT_MODELS"]
    # Must contain ONLY Document classes, NOT nested BaseModel (CustomersAddress)
    # or Enum classes (OrdersStatus).
    assert "CustomersAddress" in ns
    assert "OrdersStatus" in ns
    assert [cls.__name__ for cls in models] == ["Customers", "Orders"]
    assert all(issubclass(cls, Document) for cls in models)


def test_generate_source_with_no_collections_emits_empty_document_models():
    empty = DatabaseSchema(
        database="empty_shop",
        generated_at="2026-12-17T00:00:00Z",
        server=ServerInfo(version="8.0.0", is_atlas=False, topology="single"),
        collections=(),
    )
    source = codegen.generate_source(empty)
    ast.parse(source)
    ns = _exec_module(source, "gen_empty_models")
    assert ns["DOCUMENT_MODELS"] == []


def test_merge_into_module_preserves_existing_document_models_and_appends_new():
    schema = _sample_schema()
    initial = codegen.generate_source(schema, only=[Name("customers")])
    assert "DOCUMENT_MODELS" in initial
    merged = codegen.merge_into_module(
        initial, schema, collections=[Name("customers"), Name("orders")]
    )
    ast.parse(merged.source)
    assert merged.added == ("Orders",)
    assert merged.skipped == ("Customers",)
    # Existing class and DOCUMENT_MODELS block are preserved untouched
    assert (
        "DOCUMENT_MODELS: list[type[Document]] = [\n    Customers,\n]"
        in merged.source
    )
    assert "class Customers(Document):" in merged.source
    assert "class Orders(Document):" in merged.source
    ns = _exec_module(merged.source, "gen_merged_models")
    assert issubclass(ns["Customers"], Document)
    assert issubclass(ns["Orders"], Document)


def test_generate_app_is_deterministic_and_reuses_models_codegen():
    schema = _sample_schema()
    first = app_codegen.generate_app(schema)
    second = app_codegen.generate_app(schema)
    assert first == second

    by_path = {f.relative_path: f.content for f in first.files}
    assert set(by_path) == {"models.py", "admin.py", "app.py"}
    assert by_path["models.py"] == codegen.generate_source(schema)
    assert first.model_names == ("Customers", "Orders")
    assert first.admin_names == ("CustomersAdmin", "OrdersAdmin")
    for rel_path, content in by_path.items():
        ast.parse(content, filename=rel_path)


def test_generated_admin_executes_and_infers_exact_per_model_fields(
    tmp_path: Path,
):
    generated = app_codegen.generate_app(_sample_schema())
    app_codegen.write_generated_app(generated, tmp_path)

    payload = _run_python_in_dir(
        tmp_path,
        """
import json
from beanie.platform.admin import ModelAdmin
import admin
import models

data = {
    "customers_is_admin": issubclass(admin.CustomersAdmin, ModelAdmin),
    "orders_is_admin": issubclass(admin.OrdersAdmin, ModelAdmin),
    "customers_list_display": list(admin.CustomersAdmin.list_display),
    "customers_search_fields": list(admin.CustomersAdmin.search_fields),
    "customers_list_filter": list(admin.CustomersAdmin.list_filter),
    "orders_list_display": list(admin.OrdersAdmin.list_display),
    "orders_search_fields": list(admin.OrdersAdmin.search_fields),
    "orders_list_filter": list(admin.OrdersAdmin.list_filter),
    "registry": {
        k.__name__: v.__name__ for k, v in admin.ADMIN_REGISTRY.items()
    },
    "registry_uses_real_classes": (
        admin.ADMIN_REGISTRY[models.Customers] is admin.CustomersAdmin
        and admin.ADMIN_REGISTRY[models.Orders] is admin.OrdersAdmin
    ),
}
print(json.dumps(data))
""",
    )
    assert payload["customers_is_admin"] is True
    assert payload["orders_is_admin"] is True
    assert payload["registry"] == {
        "Customers": "CustomersAdmin",
        "Orders": "OrdersAdmin",
    }
    assert payload["registry_uses_real_classes"] is True
    # CustomersAdmin: required scalars only, never sensitive password_hash or nested address
    assert payload["customers_list_display"] == ["active", "email", "name"]
    assert payload["customers_search_fields"] == ["email", "name"]
    assert payload["customers_list_filter"] == ["active"]
    # OrdersAdmin: aliased `order-number` mapped to `order_number`, never Customers fields
    assert payload["orders_list_display"] == [
        "order_number",
        "status",
        "total",
        "shipped",
    ]
    assert payload["orders_search_fields"] == ["order_number", "status"]
    assert payload["orders_list_filter"] == ["status", "shipped"]


def test_generated_admin_handles_empty_collection_and_empty_selection(
    tmp_path: Path,
):
    empty_col_schema = DatabaseSchema(
        database="shop",
        generated_at="2026-12-17T00:00:00Z",
        server=ServerInfo(version="8.0.0", is_atlas=False, topology="single"),
        collections=(
            CollectionSchema(
                name="empty_items",
                kind="collection",
                source="inferred",
                id_type=(Scalar(BsonType.OBJECT_ID),),
                root=ObjectType(fields=()),
                stats=SampleStats(
                    sampled=0, estimated_total=0, strategy="full"
                ),
            ),
        ),
    )
    generated = app_codegen.generate_app(empty_col_schema)
    out_empty_col = tmp_path / "empty_col"
    app_codegen.write_generated_app(generated, out_empty_col)
    payload = _run_python_in_dir(
        out_empty_col,
        """
import json
import admin
import models

print(json.dumps({
    "list_display": list(admin.EmptyItemsAdmin.list_display),
    "search_fields": list(admin.EmptyItemsAdmin.search_fields),
    "list_filter": list(admin.EmptyItemsAdmin.list_filter),
    "registered": admin.ADMIN_REGISTRY[models.EmptyItems] is admin.EmptyItemsAdmin,
}))
""",
    )
    assert payload["list_display"] == []
    assert payload["search_fields"] == []
    assert payload["list_filter"] == []
    assert payload["registered"] is True

    # Empty selection (all collections excluded) still produces valid modules
    excluded_all = app_codegen.generate_app(
        _sample_schema(),
        exclude=[Name("customers"), Name("orders")],
    )
    assert excluded_all.model_names == ()
    assert excluded_all.admin_names == ()
    out_none = tmp_path / "empty_sel"
    app_codegen.write_generated_app(excluded_all, out_none)
    none_payload = _run_python_in_dir(
        out_none,
        """
import json
import admin
import models
import app as app_mod

print(json.dumps({
    "models": models.DOCUMENT_MODELS,
    "registry": admin.ADMIN_REGISTRY,
    "has_create_app": callable(app_mod.create_app),
}))
""",
    )
    assert none_payload["models"] == []
    assert none_payload["registry"] == {}
    assert none_payload["has_create_app"] is True


def test_generated_app_default_mcp_and_auth_flags_wire_real_calls():
    schema = _sample_schema()

    plain = app_codegen.generate_app(schema)
    plain_app = {f.relative_path: f.content for f in plain.files}["app.py"]
    plain_calls = _call_names(plain_app)
    assert {
        "init_beanie",
        "create_admin_app",
        "admin_lifespan",
        "mount",
    } <= plain_calls
    assert 'if __name__ == "__main__":' in plain_app
    assert "open_session" not in plain_calls
    assert "FastAPIAuth" not in plain_calls
    assert "beanie.platform.mcp" not in plain_app
    assert "beanie.auth" not in plain_app

    with_mcp = app_codegen.generate_app(
        schema, options=app_codegen.AppOptions(include_mcp=True)
    )
    mcp_app = {f.relative_path: f.content for f in with_mcp.files}["app.py"]
    mcp_calls = _call_names(mcp_app)
    assert {"open_session", "McpConfig", "local_toolbox"} <= mcp_calls
    assert "FastAPIAuth" not in mcp_calls
    assert "beanie.auth" not in mcp_app

    with_auth = app_codegen.generate_app(
        schema, options=app_codegen.AppOptions(include_auth=True)
    )
    auth_app = {f.relative_path: f.content for f in with_auth.files}["app.py"]
    auth_calls = _call_names(auth_app)
    assert {"Auth", "FastAPIAuth", "include_router", "router"} <= auth_calls
    assert "open_session" not in auth_calls
    assert "beanie.platform.mcp" not in auth_app

    with_enums = app_codegen.generate_app(
        schema, options=app_codegen.AppOptions(enums=True)
    )
    enums_models = {f.relative_path: f.content for f in with_enums.files}[
        "models.py"
    ]
    assert enums_models == codegen.generate_source(schema, enums=True)
    assert "(str, _enum.Enum)" in enums_models


def test_generate_app_respects_only_and_exclude():
    schema = _sample_schema()
    only_orders = app_codegen.generate_app(schema, only=[Name("orders")])
    assert only_orders.model_names == ("Orders",)
    assert only_orders.admin_names == ("OrdersAdmin",)
    files = {f.relative_path: f.content for f in only_orders.files}
    assert "class Orders(Document):" in files["models.py"]
    assert "class Customers" not in files["models.py"]
    assert "class OrdersAdmin(ModelAdmin):" in files["admin.py"]
    assert "CustomersAdmin" not in files["admin.py"]

    excl_orders = app_codegen.generate_app(schema, exclude=[Name("orders")])
    assert excl_orders.model_names == ("Customers",)
    assert excl_orders.admin_names == ("CustomersAdmin",)


def test_write_generated_app_creates_refuses_conflicts_all_or_nothing_and_forces(
    tmp_path: Path,
):
    generated = app_codegen.generate_app(_sample_schema())
    target = tmp_path / "nested" / "shop_app"
    written = app_codegen.write_generated_app(generated, target)
    assert [p.name for p in written] == ["models.py", "admin.py", "app.py"]
    for p in written:
        assert p.is_file()

    # Refuses overwrite without force and leaves existing content untouched
    sentinel = "# hand edited\n"
    (target / "app.py").write_text(sentinel, encoding="utf-8")
    with pytest.raises(GenerationError) as caught:
        app_codegen.write_generated_app(generated, target, force=False)
    assert "app.py" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "--force" in caught.value.beanie_hint
    assert (target / "app.py").read_text(encoding="utf-8") == sentinel

    # True all-or-nothing check: remove the FIRST file (models.py) and admin.py
    # while keeping only the LAST file (app.py). Pre-flight conflict check must
    # fail on app.py BEFORE writing models.py or admin.py.
    (target / "models.py").unlink()
    (target / "admin.py").unlink()
    with pytest.raises(GenerationError) as partial:
        app_codegen.write_generated_app(generated, target, force=False)
    assert "app.py" in str(partial.value)
    assert not (target / "models.py").exists()
    assert not (target / "admin.py").exists()
    assert (target / "app.py").read_text(encoding="utf-8") == sentinel

    # With force=True, creates missing files and overwrites existing ones
    app_codegen.write_generated_app(generated, target, force=True)
    assert (target / "models.py").is_file()
    assert (target / "admin.py").is_file()
    assert (target / "app.py").read_text(encoding="utf-8") != sentinel


def test_write_generated_app_refuses_regular_file_target(tmp_path: Path):
    generated = app_codegen.generate_app(_sample_schema())
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    with pytest.raises(GenerationError) as caught:
        app_codegen.write_generated_app(generated, blocker)
    assert str(blocker) in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "directory" in caught.value.beanie_hint.lower()


def test_validate_python_rejects_invalid_syntax_with_hint():
    with pytest.raises(GenerationError) as caught:
        app_codegen._validate_python("broken.py", "def bad(:\n")
    assert "broken.py" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "syntax error" in caught.value.beanie_hint.lower()
