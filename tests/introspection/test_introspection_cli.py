"""Feature tests for `beanie inspect`, `beanie generate`, and `beanie diff`
CLI commands and their edge cases against real unique databases."""

import ast
import contextlib
import json
import uuid
from urllib.parse import urlsplit, urlunsplit

import click
import pytest
from bson import ObjectId
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.executors import _introspect as introspect
from beanie.executors.cli import cli
from beanie.platform.introspection._serialize import loads
from tests.support.database import (
    dsn_with_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature


def server_base_uri() -> str:
    """The test server address from MONGODB_DSN with no database path."""
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


@pytest.fixture
def seeded():
    dsn = server_dsn()
    name = unique_database_name("icli")
    client = MongoClient(dsn)
    db = client[name]
    db["orders"].insert_many(
        [
            {
                "_id": ObjectId(),
                "status": "paid" if i % 2 else "new",
                "total": i * 1.5,
                "note": None if i % 2 else "x",
            }
            for i in range(10)
        ]
    )
    db["customers"].insert_many([{"name": "alice"}, {"name": "bob"}])
    try:
        yield db
    finally:
        client.drop_database(name)
        client.close()


@pytest.fixture
def runner():
    return CliRunner(env={"BEANIE_URI": server_base_uri()})


@pytest.fixture
def saved_schema(runner, seeded, tmp_path):
    path = tmp_path / "schema.json"
    result = runner.invoke(
        cli,
        ["inspect", "--database", seeded.name, "--out", str(path)],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    return path


def invoke(runner, db, *args):
    return runner.invoke(
        cli, [*args, "--database", db.name], catch_exceptions=False
    )


def offline(*args):
    return CliRunner(env={"BEANIE_URI": ""}).invoke(
        cli, list(args), catch_exceptions=False
    )


def generated_classes(source):
    tree = ast.parse(source)
    return {n.name for n in tree.body if isinstance(n, ast.ClassDef)}


MODELS_SOURCE = """
from beanie import Document


class Order(Document):
    status: str
    total: float
    note: str | None = None

    class Settings:
        name = "orders"
"""


@pytest.fixture
def write_models(tmp_path):
    def write(source: str = MODELS_SOURCE) -> str:
        name = f"cli_models_{uuid.uuid4().hex[:8]}"
        (tmp_path / f"{name}.py").write_text(source, encoding="utf-8")
        return name

    with contextlib.chdir(tmp_path):
        yield write


# ------------------------------------------------------------------ inspect


def test_inspect_prints_loadable_schema_writes_file_and_filters(
    runner, seeded, tmp_path
):
    result = invoke(runner, seeded, "inspect", "--strategy", "full")
    assert result.exit_code == 0, result.output
    schema = loads(result.stdout)
    assert schema.database == seeded.name
    assert [c.name for c in schema.collections] == ["customers", "orders"]

    target = tmp_path / "schema.json"
    out = invoke(
        runner, seeded, "inspect", "-c", "orders", "--out", str(target)
    )
    assert out.exit_code == 0, out.output
    assert [c.name for c in loads(target.read_text("utf-8")).collections] == [
        "orders"
    ]
    assert out.stdout == ""

    limited = invoke(
        runner,
        seeded,
        "inspect",
        "-c",
        "orders",
        "--strategy",
        "full",
        "--max-documents",
        "3",
    )
    orders = loads(limited.stdout).collection("orders")
    assert orders is not None
    assert orders.stats is not None
    assert orders.stats.sampled == 3

    excluded = invoke(runner, seeded, "inspect", "--exclude", "customers")
    assert [c.name for c in loads(excluded.stdout).collections] == ["orders"]


def test_inspect_ignore_validator_and_unknown_strategy(runner, seeded):
    seeded.command(
        "collMod",
        "orders",
        validator={"$jsonSchema": {"bsonType": "object"}},
        validationLevel="off",
    )
    with_validator = loads(invoke(runner, seeded, "inspect").stdout)
    ignored = loads(
        invoke(runner, seeded, "inspect", "--ignore-validator").stdout
    )
    assert with_validator.collection("orders").source == "validator"
    assert ignored.collection("orders").source == "inferred"

    bad = runner.invoke(cli, ["inspect", "--strategy", "everything"])
    assert bad.exit_code != 0
    assert "everything" in bad.output
    assert "Traceback" not in bad.output


def test_inspect_out_force_and_dangling_symlink(runner, seeded, tmp_path):
    existing = tmp_path / "schema.json"
    existing.write_text("old", encoding="utf-8")

    refused = invoke(runner, seeded, "inspect", "--out", str(existing))
    assert refused.exit_code == 1
    assert "exists" in refused.output
    assert "--force" in refused.output
    assert existing.read_text("utf-8") == "old"

    forced = invoke(
        runner, seeded, "inspect", "--out", str(existing), "--force"
    )
    assert forced.exit_code == 0, forced.output
    assert "orders" in existing.read_text("utf-8")

    fresh = tmp_path / "fresh.json"
    assert (
        invoke(
            runner, seeded, "inspect", "--out", str(fresh), "--force"
        ).exit_code
        == 0
    )
    assert "orders" in fresh.read_text("utf-8")

    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "nowhere.json")
    link_res = invoke(runner, seeded, "inspect", "--out", str(dangling))
    assert link_res.exit_code == 1
    assert "--force" in link_res.output
    assert dangling.is_symlink()


# ------------------------------------------------------------------ connecting


def test_connection_from_env_uri_and_file(seeded, tmp_path):
    base_uri = server_base_uri()
    from_env = CliRunner(
        env={"BEANIE_URI": base_uri, "BEANIE_DB": seeded.name}
    ).invoke(cli, ["inspect"], catch_exceptions=False)
    assert from_env.exit_code == 0, from_env.output
    assert loads(from_env.stdout).database == seeded.name

    from_uri = CliRunner(
        env={"BEANIE_URI": dsn_with_database(seeded.name)}
    ).invoke(cli, ["inspect"], catch_exceptions=False)
    assert from_uri.exit_code == 0, from_uri.output
    assert loads(from_uri.stdout).database == seeded.name

    from_named_env = CliRunner(env={"MY_URI": base_uri}).invoke(
        cli,
        [
            "inspect",
            "--connection-string-env",
            "MY_URI",
            "--database",
            seeded.name,
        ],
        catch_exceptions=False,
    )
    assert from_named_env.exit_code == 0, from_named_env.output

    uri_file = tmp_path / "uri.txt"
    uri_file.write_text(base_uri + "\n", encoding="utf-8")
    uri_file.chmod(0o600)
    from_file = CliRunner().invoke(
        cli,
        [
            "inspect",
            "--connection-string-file",
            str(uri_file),
            "--database",
            seeded.name,
        ],
        catch_exceptions=False,
    )
    assert from_file.exit_code == 0, from_file.output


def test_missing_connection_missing_db_and_redacted_secrets(runner, seeded):
    no_uri = CliRunner(env={"BEANIE_URI": ""}).invoke(
        cli, ["inspect", "--database", seeded.name]
    )
    assert no_uri.exit_code != 0
    assert "connection string" in no_uri.output

    no_db = CliRunner(
        env={"BEANIE_URI": server_base_uri(), "BEANIE_DB": ""}
    ).invoke(cli, ["inspect"])
    assert no_db.exit_code != 0
    assert "database" in no_db.output

    parts = urlsplit(server_dsn())
    bad_uri = urlunsplit(
        parts._replace(
            netloc="user:hunter2secret@nonexistent.invalid:1",
            path="/db",
            query="",
        )
    )
    unreachable = CliRunner().invoke(
        cli,
        [
            "inspect",
            "--connection-string",
            bad_uri,
            "--connect-timeout-ms",
            "300",
        ],
    )
    assert unreachable.exit_code != 0
    assert "hunter2secret" not in unreachable.output
    assert "could not read" in unreachable.output

    clean = invoke(
        runner, seeded, "inspect", "--connection-string", server_base_uri()
    )
    scheme_prefix = f"{parts.scheme}://"
    assert scheme_prefix not in clean.output
    assert json.loads(clean.stdout)["database"] == seeded.name


def test_live_inspect_turns_bad_sample_size_into_click_exception():
    with pytest.raises(click.ClickException) as raised:
        introspect._inspect_live(
            uri=server_base_uri(),
            uri_env=None,
            uri_file=None,
            database=None,
            connect_timeout_ms=1000,
            collections=[],
            collection_prefixes=[],
            excludes=[],
            exclude_prefixes=[],
            strategy="sample",
            size=0,
            max_documents=None,
            max_time_ms=1000,
            ignore_validator=False,
        )
    assert raised.value.message == "size must be at least 1, got 0"


# ------------------------------------------------------------------ generate


def test_generate_stdout_all_globs_out_and_enums(runner, seeded, tmp_path):
    one = invoke(runner, seeded, "generate", "models", "-c", "orders")
    assert one.exit_code == 0, one.output
    assert generated_classes(one.stdout) == {"Orders"}
    assert "class Orders(Document)" in one.stdout
    assert "DOCUMENT_MODELS" in one.stdout

    both = invoke(runner, seeded, "generate", "models", "--all")
    assert generated_classes(both.stdout) == {"Orders", "Customers"}
    assert "DOCUMENT_MODELS" in both.stdout

    globbed = invoke(
        runner,
        seeded,
        "generate",
        "models",
        "--collection-prefix",
        "ord",
        "-c",
        "customers",
    )
    assert generated_classes(globbed.stdout) == {"Orders", "Customers"}

    out_file = tmp_path / "pkg" / "gen.py"
    written = invoke(
        runner,
        seeded,
        "generate",
        "models",
        "-c",
        "orders",
        "--out",
        str(out_file),
    )
    assert written.exit_code == 0, written.output
    assert "class Orders" in out_file.read_text("utf-8")

    seeded["orders"].insert_many(
        [{"status": "paid" if i % 2 else "new"} for i in range(80)]
    )
    plain = invoke(runner, seeded, "generate", "models", "-c", "orders")
    with_enums = invoke(
        runner, seeded, "generate", "models", "-c", "orders", "--enums"
    )
    assert "Enum" not in plain.stdout
    assert "(str, _enum.Enum)" in with_enums.stdout
    assert plain.exit_code == with_enums.exit_code == 0


def test_generate_creates_extends_and_preserves_modules(
    runner, seeded, tmp_path
):
    with contextlib.chdir(tmp_path):
        created = invoke(
            runner,
            seeded,
            "generate",
            "models",
            "-c",
            "orders",
            "--models",
            "app.models",
        )
        assert created.exit_code == 0, created.output
        target = tmp_path / "app" / "models.py"
        assert target.is_file()
        assert generated_classes(target.read_text("utf-8")) == {"Orders"}
        assert "created" in created.output

        pkg_dir = tmp_path / "pkg" / "models"
        pkg_dir.mkdir(parents=True)
        pkg_init = pkg_dir / "__init__.py"
        pkg_init.write_text("", encoding="utf-8")
        invoke(
            runner,
            seeded,
            "generate",
            "models",
            "-c",
            "orders",
            "--models",
            "pkg.models",
        )
        assert "class Orders" in pkg_init.read_text("utf-8")

        existing = tmp_path / "models.py"
        existing.write_text(
            "from beanie import Document\n\n\n"
            "class Orders(Document):\n"
            "    # hand written\n"
            "    total: float = 0.0\n",
            encoding="utf-8",
        )
        extended = invoke(
            runner, seeded, "generate", "models", "--all", "--models", "models"
        )
        assert extended.exit_code == 0, extended.output
        source = existing.read_text("utf-8")
        assert "# hand written" in source
        assert source.count("class Orders(") == 1
        assert generated_classes(source) == {"Orders", "Customers"}
        assert "added Customers" in extended.output
        assert "Orders" in extended.output.split("left alone:")[1]

        first = existing.read_text("utf-8")
        again = invoke(
            runner,
            seeded,
            "generate",
            "models",
            "--all",
            "--models",
            "models",
            "--strategy",
            "full",
        )
        assert existing.read_text("utf-8") == first
        assert "added nothing" in again.output

        dry = invoke(
            runner,
            seeded,
            "generate",
            "models",
            "-c",
            "orders",
            "--models",
            "dry_models",
            "--dry-run",
        )
        assert dry.exit_code == 0, dry.output
        assert not (tmp_path / "dry_models.py").exists()
        assert "class Orders(Document)" in dry.stdout
        assert "dry run" in dry.output

        broken = tmp_path / "broken_models.py"
        broken.write_text("def broken(:\n", encoding="utf-8")
        bad = invoke(
            runner,
            seeded,
            "generate",
            "models",
            "-c",
            "orders",
            "--models",
            "broken_models",
        )
        assert bad.exit_code != 0
        assert "not valid Python" in bad.output
        assert broken.read_text("utf-8") == "def broken(:\n"


def test_generate_from_saved_schema_and_merging_selections(
    saved_schema, tmp_path
):
    res = offline(
        "generate", "models", "--schema", str(saved_schema), "-c", "orders"
    )
    assert res.exit_code == 0, res.output
    assert generated_classes(res.stdout) == {"Orders"}

    broken = tmp_path / "broken.json"
    broken.write_text("this is not a schema", encoding="utf-8")
    bad = offline(
        "generate", "models", "--schema", str(broken), "-c", "orders"
    )
    assert bad.exit_code != 0
    assert str(broken) in bad.output
    assert "Traceback" not in bad.output

    selected = tmp_path / "selected.py"
    selected.write_text("KEEP = 1\n", encoding="utf-8")
    sel_res = offline(
        "generate",
        "models",
        "--schema",
        str(saved_schema),
        "-c",
        "orders",
        "--out",
        str(selected),
    )
    assert sel_res.exit_code == 0, sel_res.output
    written = selected.read_text("utf-8")
    assert "KEEP = 1" in written
    assert "class Orders" in written
    assert "class Customers" not in written

    excluded = tmp_path / "excluded.py"
    excluded.write_text("KEEP = 1\n", encoding="utf-8")
    exc_res = offline(
        "generate",
        "models",
        "--schema",
        str(saved_schema),
        "--all",
        "--exclude",
        "customers",
        "--out",
        str(excluded),
    )
    assert exc_res.exit_code == 0, exc_res.output
    exc_written = excluded.read_text("utf-8")
    assert "class Orders" in exc_written
    assert "class Customers" not in exc_written


def test_generate_usage_errors_views_and_empty_collection(runner, seeded):
    no_sel = runner.invoke(
        cli, ["generate", "models", "--database", seeded.name]
    )
    assert no_sel.exit_code != 0
    assert "--collection" in no_sel.output

    both_out = runner.invoke(
        cli,
        [
            "generate",
            "models",
            "--all",
            "--models",
            "a",
            "--out",
            "b.py",
            "--database",
            seeded.name,
        ],
    )
    assert both_out.exit_code != 0
    assert "choose one" in both_out.output

    unknown = invoke(runner, seeded, "generate", "models", "-c", "nope")
    assert unknown.exit_code != 0
    assert "no collection matches 'nope'" in unknown.output

    seeded.command("create", "orders_view", viewOn="orders", pipeline=[])
    view_res = invoke(
        runner, seeded, "generate", "models", "-c", "orders_view"
    )
    assert view_res.exit_code != 0
    assert "views are not supported" in view_res.output

    bad_mod = invoke(
        runner,
        seeded,
        "generate",
        "models",
        "-c",
        "orders",
        "--models",
        "a-b.c",
    )
    assert bad_mod.exit_code != 0
    assert "not a valid module path" in bad_mod.output

    seeded.create_collection("empty")
    empty_res = invoke(runner, seeded, "generate", "models", "-c", "empty")
    assert empty_res.exit_code == 0, empty_res.output
    assert "is empty" in empty_res.output


# ------------------------------------------------------------------ diff


def test_diff_matching_errors_fail_on_and_json_output(
    runner, seeded, write_models
):
    matching = write_models()
    ok = invoke(runner, seeded, "diff", "--models", matching)
    assert ok.exit_code == 0, ok.output
    assert "No differences found." in ok.stdout

    wrong_type = write_models(
        MODELS_SOURCE.replace("total: float", "total: int")
    )
    err = invoke(runner, seeded, "diff", "--models", wrong_type)
    assert err.exit_code == 1
    assert "type_mismatch" in err.stdout
    assert "orders" in err.stdout
    assert "total" in err.stdout

    never = invoke(
        runner, seeded, "diff", "--models", wrong_type, "--fail-on", "never"
    )
    assert never.exit_code == 0
    assert "type_mismatch" in never.stdout

    as_json = invoke(
        runner,
        seeded,
        "diff",
        "--models",
        wrong_type,
        "--format",
        "json",
        "--fail-on",
        "never",
    )
    data = json.loads(as_json.stdout)
    assert data["summary"]["error"] >= 1
    assert data["items"][0]["collection"] == "orders"

    warn_only = write_models(
        MODELS_SOURCE.replace("    note: str | None = None\n", "")
    )
    default_warn = invoke(runner, seeded, "diff", "--models", warn_only)
    assert default_warn.exit_code == 0
    assert "field_unexpected" in default_warn.stdout
    strict_warn = invoke(
        runner, seeded, "diff", "--models", warn_only, "--fail-on", "warning"
    )
    assert strict_warn.exit_code == 1


def test_diff_collection_filtering_missing_and_saved_schema(
    runner, seeded, saved_schema, write_models, tmp_path
):
    matching = write_models()
    quiet = invoke(runner, seeded, "diff", "--models", matching)
    assert "customers" not in quiet.stdout

    loud = invoke(
        runner, seeded, "diff", "--models", matching, "--all-collections"
    )
    assert "collection_unexpected" in loud.stdout
    assert "customers" in loud.stdout

    with_ghost = write_models(
        MODELS_SOURCE + "\n\nclass Ghost(Document):\n    value: int\n"
    )
    missing = invoke(runner, seeded, "diff", "--models", with_ghost)
    assert "collection_missing" in missing.stdout
    assert "Ghost" in missing.stdout

    filtered = invoke(
        runner, seeded, "diff", "--models", with_ghost, "-c", "orders"
    )
    assert "Ghost" not in filtered.stdout

    no_match = invoke(
        runner, seeded, "diff", "--models", matching, "-c", "customers"
    )
    assert no_match.exit_code != 0
    assert "no model matches the selected collections" in no_match.output

    wrong_type = write_models(
        MODELS_SOURCE.replace("total: float", "total: int")
    )
    offline_diff = offline(
        "diff", "--models", wrong_type, "--schema", str(saved_schema)
    )
    assert offline_diff.exit_code == 1
    assert "type_mismatch" in offline_diff.stdout

    offline_plain = offline(
        "diff", "--models", matching, "--schema", str(saved_schema)
    )
    offline_all = offline(
        "diff",
        "--models",
        matching,
        "--schema",
        str(saved_schema),
        "--all-collections",
    )
    assert "customers" not in offline_plain.stdout
    assert "customers" in offline_all.stdout

    broken = tmp_path / "broken.json"
    broken.write_text("this is not a schema", encoding="utf-8")
    bad_schema = offline("diff", "--models", matching, "--schema", str(broken))
    assert bad_schema.exit_code != 0
    assert str(broken) in bad_schema.output


def test_diff_usage_errors_and_secret_redaction(runner, seeded, write_models):
    no_models = runner.invoke(cli, ["diff", "--database", seeded.name])
    assert no_models.exit_code != 0
    assert "--models" in no_models.output

    write_models()
    bad_import = invoke(
        runner, seeded, "diff", "--models", "no_such_module_xyz"
    )
    assert bad_import.exit_code != 0
    assert "could not import" in bad_import.output

    matching = write_models()
    scheme_prefix = f"{urlsplit(server_dsn()).scheme}://"
    clean = invoke(
        runner,
        seeded,
        "diff",
        "--models",
        matching,
        "--connection-string",
        server_base_uri(),
    )
    assert scheme_prefix not in clean.output


async def test_diff_clean_revision_soft_delete_and_excluded_fields_reports_no_drift(
    runner, write_models, tmp_path
):
    import asyncio
    import importlib.util

    from tests.support.database import init_on, scratch_database

    source = """
from pydantic import Field
from beanie import Document


class VersionedNote(Document):
    title: str

    class Settings:
        name = "versioned_notes"
        use_revision = True


class SoftNote(Document):
    title: str

    class Settings:
        name = "soft_notes"
        use_soft_delete = True


class CustomServiceNote(Document):
    title: str

    class Settings:
        name = "custom_service_notes"
        use_revision = True
        revision_key = "rev_tag"
        use_soft_delete = True
        deleted_key = "removed_at"


class ScratchNote(Document):
    name: str
    scratch: str = Field(exclude=True)
    opt_scratch: str = Field(default="x", exclude=True)

    class Settings:
        name = "scratch_notes"
"""
    mod_name = write_models(source)
    spec = importlib.util.spec_from_file_location(
        mod_name, tmp_path / f"{mod_name}.py"
    )
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    async with scratch_database("icli_clean") as db:
        await init_on(
            db,
            mod.VersionedNote,
            mod.SoftNote,
            mod.CustomServiceNote,
            mod.ScratchNote,
        )
        await mod.VersionedNote(title="v1").insert()
        active_soft = await mod.SoftNote(title="keep").insert()
        assert active_soft.id is not None
        deleted_soft = await mod.SoftNote(title="gone").insert()
        await deleted_soft.delete()
        custom_active = await mod.CustomServiceNote(title="c1").insert()
        assert custom_active.id is not None
        custom_deleted = await mod.CustomServiceNote(title="c2").insert()
        await custom_deleted.delete()
        await mod.ScratchNote(name="apple", scratch="tmp").insert()

        result = await asyncio.to_thread(
            invoke,
            runner,
            db,
            "diff",
            "--models",
            mod_name,
            "--strategy",
            "full",
            "--fail-on",
            "warning",
        )
        assert result.exit_code == 0, result.output
        assert "No differences found." in result.output


def test_generate_models_merge_recognizes_renamed_class_settings_name(
    runner, seeded, write_models, tmp_path
):
    source = """
from beanie import Document


class CustomerOrder(Document):
    status: str
    total: float
    note: str | None = None

    class Settings:
        name = "orders"
"""
    mod_name = write_models(source)
    merged = invoke(
        runner,
        seeded,
        "generate",
        "models",
        "--all",
        "--models",
        mod_name,
    )
    assert merged.exit_code == 0, merged.output
    updated = (tmp_path / f"{mod_name}.py").read_text(encoding="utf-8")
    assert "class Orders(" not in updated
    assert "class CustomerOrder(" in updated
    assert "class Customers(" in updated

    diff_result = invoke(
        runner,
        seeded,
        "diff",
        "--models",
        mod_name,
        "--strategy",
        "full",
    )
    assert diff_result.exit_code == 0, diff_result.output
    assert "No differences found." in diff_result.output
