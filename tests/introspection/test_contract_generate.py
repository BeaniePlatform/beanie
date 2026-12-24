"""Contract tests for the `beanie generate` CLI group (`models` and `app`)
and its error/hint promises."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import click
import pytest
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.executors.cli import cli
from beanie.platform.introspection import _app_codegen as app_codegen
from beanie.platform.introspection._ir import (
    BsonType,
    CollectionSchema,
    DatabaseSchema,
    FieldSchema,
    Hints,
    ObjectType,
    Scalar,
    ServerInfo,
)
from beanie.platform.introspection._serialize import dumps
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.contract


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


def _minimal_schema() -> DatabaseSchema:
    return DatabaseSchema(
        database="contract_shop",
        generated_at="2026-12-17T00:00:00Z",
        server=ServerInfo(version="8.0.0", is_atlas=False, topology="single"),
        collections=(
            CollectionSchema(
                name="accounts",
                kind="collection",
                source="inferred",
                id_type=(Scalar(BsonType.OBJECT_ID),),
                root=ObjectType(
                    fields=(
                        FieldSchema(
                            name="username",
                            types=(Scalar(BsonType.STRING),),
                            required=True,
                        ),
                        FieldSchema(
                            name="api_secret",
                            types=(Scalar(BsonType.STRING),),
                            required=True,
                            hints=Hints(sensitive=True),
                        ),
                    )
                ),
            ),
            CollectionSchema(
                name="accounts_view",
                kind="view",
                source="inferred",
                id_type=(),
                root=ObjectType(),
                view_of="accounts",
            ),
        ),
    )


def test_generate_command_is_a_group_with_models_and_app_subcommands():
    ctx = click.Context(cli)
    group = cli.get_command(ctx, "generate")
    assert isinstance(group, click.Group)
    subcommands = set(group.list_commands(click.Context(group, parent=ctx)))
    assert subcommands == {"models", "app"}


def test_generate_models_emits_document_models_from_saved_schema(
    tmp_path: Path,
):
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(dumps(_minimal_schema()), encoding="utf-8")
    res = CliRunner().invoke(
        cli,
        ["generate", "models", "--schema", str(schema_file), "--all"],
    )
    assert res.exit_code == 0, res.output
    assert "class Accounts(Document):" in res.stdout
    assert "DOCUMENT_MODELS: list[type[Document]] = [" in res.stdout
    assert "Accounts," in res.stdout


def test_generate_app_refuses_without_selection_options(tmp_path: Path):
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(dumps(_minimal_schema()), encoding="utf-8")
    res = CliRunner().invoke(
        cli,
        [
            "generate",
            "app",
            "--schema",
            str(schema_file),
            "--out",
            str(tmp_path / "out"),
        ],
    )
    assert res.exit_code == 2
    assert "--collection" in res.output
    assert "--all" in res.output


def test_generate_app_refuses_existing_files_without_force_with_hint(
    tmp_path: Path,
):
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(dumps(_minimal_schema()), encoding="utf-8")
    out_dir = tmp_path / "existing_app"
    out_dir.mkdir()
    existing = out_dir / "app.py"
    existing.write_text("# keep\n", encoding="utf-8")

    res = CliRunner().invoke(
        cli,
        [
            "generate",
            "app",
            "--schema",
            str(schema_file),
            "--all",
            "--out",
            str(out_dir),
        ],
    )
    assert res.exit_code == 1
    assert "Traceback" not in res.output
    assert "app.py" in res.output
    assert "--force" in res.output
    assert existing.read_text(encoding="utf-8") == "# keep\n"
    assert not (out_dir / "models.py").exists()


def test_generate_app_refuses_regular_file_target_invalid_schema_unknown_and_view(
    tmp_path: Path,
):
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(dumps(_minimal_schema()), encoding="utf-8")

    # --out pointing to an existing regular file
    blocker = tmp_path / "regular_file"
    blocker.write_text("x", encoding="utf-8")
    file_target = CliRunner().invoke(
        cli,
        [
            "generate",
            "app",
            "--schema",
            str(schema_file),
            "--all",
            "--out",
            str(blocker),
        ],
    )
    assert file_target.exit_code != 0
    assert "Traceback" not in file_target.output
    assert str(blocker) in file_target.output

    # Non-UTF-8 --schema file
    bad_utf8 = tmp_path / "bin.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    bad_schema = CliRunner().invoke(
        cli,
        [
            "generate",
            "app",
            "--schema",
            str(bad_utf8),
            "--all",
            "--out",
            str(tmp_path / "out_bin"),
        ],
    )
    assert bad_schema.exit_code == 1
    assert "Traceback" not in bad_schema.output
    assert "UTF-8" in bad_schema.output
    assert "bin.json" in bad_schema.output

    # Unknown collection -c nope
    unknown = CliRunner().invoke(
        cli,
        [
            "generate",
            "app",
            "--schema",
            str(schema_file),
            "-c",
            "nope",
            "--out",
            str(tmp_path / "out_unknown"),
        ],
    )
    assert unknown.exit_code == 1
    assert "Traceback" not in unknown.output
    assert "no collection matches 'nope'" in unknown.output

    # View collection
    view = CliRunner().invoke(
        cli,
        [
            "generate",
            "app",
            "--schema",
            str(schema_file),
            "-c",
            "accounts_view",
            "--out",
            str(tmp_path / "out_view"),
        ],
    )
    assert view.exit_code == 1
    assert "Traceback" not in view.output
    assert "views are not supported" in view.output


def test_generate_app_cli_never_embeds_connection_uri_or_credentials(
    tmp_path: Path,
):
    name = unique_database_name("contract_cred")
    client: MongoClient[dict[str, object]] = MongoClient(server_dsn())
    db = client[name]
    db["accounts"].insert_one({"username": "alice"})
    try:
        base = urlsplit(_server_base_uri())
        sentinel = "beanie_cred_probe_sentinel"
        query = (
            f"{base.query}&appName={sentinel}"
            if base.query
            else f"appName={sentinel}"
        )
        probe_uri = urlunsplit(base._replace(query=query))
        out_dir = tmp_path / "cred_app"
        res = CliRunner().invoke(
            cli,
            [
                "generate",
                "app",
                "--connection-string",
                probe_uri,
                "--database",
                name,
                "--all",
                "--out",
                str(out_dir),
            ],
        )
        assert res.exit_code == 0, res.output
        app_src = (out_dir / "app.py").read_text(encoding="utf-8")
        assert "BEANIE_URI" in app_src
        assert "BEANIE_DB" in app_src
        for filename in ("models.py", "admin.py", "app.py"):
            content = (out_dir / filename).read_text(encoding="utf-8")
            assert probe_uri not in content
            assert sentinel not in content
            non_default = "\n".join(
                line
                for line in content.splitlines()
                if 'os.environ.get("BEANIE_URI"' not in line
            )
            assert _server_base_uri() not in non_default
            if base.port is not None:
                assert str(base.port) not in non_default
    finally:
        client.drop_database(name)
        client.close()


def test_generate_app_excludes_sensitive_fields_from_admin_options():
    generated = app_codegen.generate_app(_minimal_schema())
    admin_src = {f.relative_path: f.content for f in generated.files}[
        "admin.py"
    ]
    assert "api_secret" not in admin_src
    assert "username" in admin_src


def test_admin_and_mcp_server_missing_models_hint_names_generate_subcommands():
    dsn = _server_base_uri()

    admin_res = CliRunner().invoke(
        cli,
        [
            "admin",
            "--run",
            "local",
            "--connection-string",
            dsn,
            "--database",
            "generate_hint",
        ],
    )
    assert admin_res.exit_code != 0
    assert "Traceback" not in admin_res.output
    assert "beanie generate models" in admin_res.output
    assert "beanie generate app" in admin_res.output

    mcp_res = CliRunner().invoke(
        cli,
        [
            "mcp",
            "--run",
            "server",
            "--transport",
            "http",
            "--connection-string",
            dsn,
            "--database",
            "generate_hint",
        ],
    )
    assert mcp_res.exit_code != 0
    assert "Traceback" not in mcp_res.output
    assert "beanie generate models" in mcp_res.output
    assert "beanie generate app" in mcp_res.output
