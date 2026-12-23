"""Scenario tests for unified network start checks and `--keys-file` /
`BEANIE_KEYS` across admin, mcp, notebook-runner, and migrations."""

from __future__ import annotations

import base64
import contextlib
import secrets
import socket
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Annotated, Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie import Document
from beanie.exceptions import InitError
from beanie.executors._common import app_models
from beanie.executors.cli import cli
from beanie.fields import AesGcm256, Encrypted, Keys
from tests.support.database import server_dsn
from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    read_until,
    stop,
)
from tests.support.servers import FREE_PORT, LOCALHOST

pytestmark = pytest.mark.scenario

pytest.importorskip("cryptography")


class VaultEntry(Document):
    label: str
    secret_note: Annotated[str, Encrypted(AesGcm256())]

    class Settings:
        name = "vault_entries"


def _write_plain_models(folder: Path, prefix: str) -> str:
    mod_name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    (folder / f"{mod_name}.py").write_text(
        "from beanie import Document\n\n"
        "class Order(Document):\n"
        "    code: str\n"
        "    class Settings:\n"
        '        name = "orders"\n',
        encoding="utf-8",
    )
    return mod_name


def _write_encrypted_models(folder: Path, prefix: str) -> str:
    mod_name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    (folder / f"{mod_name}.py").write_text(
        "from typing import Annotated\n"
        "from beanie import Document\n"
        "from beanie.fields import AesGcm256, Encrypted\n\n"
        "class VaultRecord(Document):\n"
        "    label: str\n"
        "    secret_note: Annotated[str, Encrypted(AesGcm256())]\n"
        "    class Settings:\n"
        '        name = "vault_records"\n',
        encoding="utf-8",
    )
    return mod_name


def _write_key_file(folder: Path, raw: bytes, name: str = "root.key") -> Path:
    path = folder / name
    path.write_text(
        base64.b64encode(raw).decode("ascii") + "\n", encoding="utf-8"
    )
    path.chmod(0o600)
    return path


@contextlib.contextmanager
def _occupied_loopback_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    try:
        yield sock.getsockname()[1]
    finally:
        sock.close()


def test_mcp_server_refuses_non_loopback_plain_http_without_proxy_headers(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    pytest.importorskip("mcp")
    mod_name = _write_plain_models(tmp_path, "mcp_net")
    with contextlib.chdir(tmp_path):
        result = CliRunner().invoke(
            cli,
            [
                "mcp",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                "--run",
                "server",
                "--transport",
                "http",
                "--host",
                "0.0.0.0",
            ],
        )
    assert result.exit_code == 1
    assert "--proxy-headers" in result.output
    assert "127.0.0.1" in result.output
    assert "beanie mcp user create" not in result.output
    assert "Traceback" not in result.output


def test_mcp_server_refuses_forwarded_allow_ips_without_proxy_headers(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    pytest.importorskip("mcp")
    mod_name = _write_plain_models(tmp_path, "mcp_fwd")
    with contextlib.chdir(tmp_path):
        result = CliRunner().invoke(
            cli,
            [
                "mcp",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                "--run",
                "server",
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--forwarded-allow-ips",
                "10.0.0.5",
            ],
        )
    assert result.exit_code == 1
    assert "forwarded_allow_ips" in result.output
    assert "--proxy-headers" in result.output
    assert "Traceback" not in result.output


def test_mcp_server_wildcard_forwarded_allow_ips_warns_with_hint(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    pytest.importorskip("mcp")
    mod_name = _write_plain_models(tmp_path, "mcp_wild")
    with contextlib.chdir(tmp_path):
        result = CliRunner().invoke(
            cli,
            [
                "mcp",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                "--run",
                "server",
                "--transport",
                "http",
                "--host",
                "0.0.0.0",
                "--proxy-headers",
                "--forwarded-allow-ips",
                "10.0.0.1,*",
            ],
        )
    assert result.exit_code == 1
    assert "X-Forwarded-*" in result.output
    assert "list the addresses of your proxy instead" in result.output
    assert "beanie mcp user create" in result.output
    assert "Traceback" not in result.output


def test_admin_fails_before_banner_when_encrypted_model_has_no_keys(
    sync_database: Database[Any],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    pytest.importorskip("fastapi")
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    mod_name = _write_encrypted_models(tmp_path, "adm_enc")
    with contextlib.chdir(tmp_path):
        result = CliRunner().invoke(
            cli,
            [
                "admin",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--models",
                mod_name,
            ],
        )
    assert result.exit_code == 1
    assert "keys" in result.output.lower()
    assert "Beanie admin:" not in result.output
    assert "Stop with Ctrl+C" not in result.output
    assert "Traceback" not in result.output


def _serve_until_banner(
    folder: Path, argv: list[str], env: dict[str, str], banner: str
) -> tuple[str, str]:
    """Start `beanie` with `argv` as a child that serves, read its output
    until `banner`, end it, and return what was read before and after the
    end. The banner is printed only when the server listens, which is after
    the models are initialised (so after the keys were accepted)."""
    port_free = socket.socket()
    port_free.bind((LOCALHOST, FREE_PORT))
    port = port_free.getsockname()[1]
    port_free.close()
    child_env = environment_without_coverage()
    child_env.update(env)
    child_env["HOME"] = str(folder)
    child_env["PYTHONPATH"] = f"{REPOSITORY}:{folder}"
    code = (
        "import sys\n"
        f"sys.argv = {['beanie', *argv, '--port', str(port)]!r}\n"
        "from beanie.executors.cli import cli\n"
        "cli()\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        cwd=folder,
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        read = read_until(process, banner, 30.0)
    finally:
        rest = stop(process)
    return read, rest


@pytest.mark.parametrize("source", ["file", "env", "default_env"])
def test_admin_accepts_keys_and_initializes_encrypted_model_before_banner(
    sync_database: Database[Any],
    tmp_path: Path,
    monkeypatch: Any,
    source: str,
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    mod_name = _write_encrypted_models(tmp_path, f"adm_ok_{source}")
    raw = secrets.token_bytes(32)
    b64 = base64.b64encode(raw).decode("ascii")
    extra_args: list[str] = []
    env: dict[str, str] = {}
    if source == "file":
        extra_args = ["--keys-file", str(_write_key_file(tmp_path, raw))]
    elif source == "env":
        extra_args = ["--keys-env", "ADMIN_ENC_KEY"]
        env = {"ADMIN_ENC_KEY": b64}
    else:
        env = {"BEANIE_KEYS": b64}
    read, rest = _serve_until_banner(
        tmp_path,
        [
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--models",
            mod_name,
            *extra_args,
        ],
        env,
        "Stop with Ctrl+C",
    )
    # the banner is printed only once the server listens, after the
    # encrypted model was initialised with the keys
    assert f"Beanie admin: http://{LOCALHOST}:" in read, read + rest
    assert "init_beanie was given no keys" not in read + rest


def test_admin_server_mode_prints_banner_after_encrypted_model_init(
    sync_database: Database[Any],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    mod_name = _write_encrypted_models(tmp_path, "adm_srv_enc")
    key_file = _write_key_file(tmp_path, secrets.token_bytes(32))
    created = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "user",
            "create",
            "ops",
            "--role",
            "admin",
        ],
    )
    assert created.exit_code == 0, created.output

    read, rest = _serve_until_banner(
        tmp_path,
        [
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--models",
            mod_name,
            "--run",
            "server",
            "--keys-file",
            str(key_file),
            "--open",
        ],
        {"BEANIE_SECRET": "s" * 48, "BROWSER": "true"},
        "People log in with the users of the database.",
    )
    assert f"Beanie admin (server mode): http://{LOCALHOST}:" in read, (
        read + rest
    )
    assert "init_beanie was given no keys" not in read + rest


@pytest.mark.parametrize("source", ["file", "env", "default_env"])
def test_mcp_server_accepts_keys_for_encrypted_model_and_reaches_users_check(
    sync_database: Database[Any],
    tmp_path: Path,
    monkeypatch: Any,
    source: str,
) -> None:
    pytest.importorskip("mcp")
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    mod_name = _write_encrypted_models(tmp_path, f"mcp_enc_{source}")
    raw = secrets.token_bytes(32)
    b64 = base64.b64encode(raw).decode("ascii")
    extra_args: list[str] = []
    env: dict[str, str] = {}
    if source == "file":
        extra_args = ["--keys-file", str(_write_key_file(tmp_path, raw))]
    elif source == "env":
        extra_args = ["--keys-env", "MCP_ENC_KEY"]
        env = {"MCP_ENC_KEY": b64}
    else:
        env = {"BEANIE_KEYS": b64}

    with contextlib.chdir(tmp_path):
        no_keys = CliRunner().invoke(
            cli,
            [
                "mcp",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                "--run",
                "server",
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
            ],
        )
        assert no_keys.exit_code == 1
        assert "keys" in no_keys.output.lower()
        assert "beanie mcp user create" not in no_keys.output

        with_keys = CliRunner(env=env).invoke(
            cli,
            [
                "mcp",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                *extra_args,
                "--run",
                "server",
                "--transport",
                "http",
                "--host",
                "0.0.0.0",
                "--proxy-headers",
            ],
        )
        assert with_keys.exit_code == 1
        assert "beanie mcp user create" in with_keys.output
        assert "Traceback" not in with_keys.output


def test_mcp_local_http_requires_and_accepts_keys_for_encrypted_model(
    sync_database: Database[Any],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    mod_name = _write_encrypted_models(tmp_path, "mcp_local_enc")
    key_file = _write_key_file(tmp_path, secrets.token_bytes(32))
    with contextlib.chdir(tmp_path):
        no_keys = CliRunner().invoke(
            cli,
            [
                "mcp",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                "--run",
                "local",
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
            ],
        )
        assert no_keys.exit_code == 1
        assert "keys" in no_keys.output.lower()

        with _occupied_loopback_port() as port:
            with_keys = CliRunner().invoke(
                cli,
                [
                    "mcp",
                    "--connection-string",
                    server_dsn(),
                    "--database",
                    sync_database.name,
                    "--models",
                    mod_name,
                    "--keys-file",
                    str(key_file),
                    "--run",
                    "local",
                    "--transport",
                    "http",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
            )
        assert "init_beanie was given no keys" not in with_keys.output
        assert "No such option" not in with_keys.output


async def test_app_models_passes_keys_to_init_beanie(
    sync_database: Database[Any],
) -> None:
    raw = secrets.token_bytes(32)
    with pytest.raises(InitError, match="no keys"):
        async with app_models(server_dsn(), sync_database.name, [VaultEntry]):
            pass

    async with app_models(
        server_dsn(),
        sync_database.name,
        [VaultEntry],
        keys=Keys(root=raw),
    ):
        created = await VaultEntry(
            label="alpha", secret_note="my-secret"
        ).insert()
        stored = sync_database["vault_entries"].find_one({"_id": created.id})
        assert stored is not None
        assert isinstance(stored["secret_note"], bytes)
        assert b"my-secret" not in stored["secret_note"]
        loaded = await VaultEntry.get(created.id)
        assert loaded is not None
        assert loaded.secret_note.reveal() == "my-secret"


def test_migrations_run_supports_keys_file_keys_env_and_beanie_keys(
    sync_database: Database[Any],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    (mig_dir / "20260101_seed_encrypted.py").write_text(
        "from typing import Annotated\n"
        "from beanie import Document\n"
        "from beanie.fields import AesGcm256, Encrypted\n"
        "from beanie.migrations import free_fall_migration\n\n"
        "class MigratedSecret(Document):\n"
        "    label: str\n"
        "    secret_note: Annotated[str, Encrypted(AesGcm256())]\n"
        "    class Settings:\n"
        '        name = "migrated_secrets"\n\n'
        "class Forward:\n"
        "    @free_fall_migration(document_models=[MigratedSecret])\n"
        "    async def seed(self, session):\n"
        '        await MigratedSecret(label="m1", secret_note="classified-42").insert(session=session)\n',
        encoding="utf-8",
    )
    raw = secrets.token_bytes(32)
    b64 = base64.b64encode(raw).decode("ascii")
    key_file = _write_key_file(tmp_path, raw)

    # Without keys, migration refuses loudly.
    no_keys = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--out",
            str(mig_dir),
            "--no-use-transaction",
        ],
    )
    assert no_keys.exit_code == 1
    assert "keys" in no_keys.output.lower()
    assert "Traceback" not in no_keys.output

    # With --keys-file, migration succeeds and stores ciphertext in MongoDB.
    with_file = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--out",
            str(mig_dir),
            "--no-use-transaction",
            "--keys-file",
            str(key_file),
        ],
    )
    assert with_file.exit_code == 0, with_file.output
    stored = sync_database["migrated_secrets"].find_one({"label": "m1"})
    assert stored is not None
    assert isinstance(stored["secret_note"], bytes)
    assert b"classified-42" not in stored["secret_note"]

    # Second migration using BEANIE_KEYS env var (and verifying pyproject.toml keys is ignored).
    (mig_dir / "20260102_second_encrypted.py").write_text(
        "from typing import Annotated\n"
        "from beanie import Document\n"
        "from beanie.fields import AesGcm256, Encrypted\n"
        "from beanie.migrations import free_fall_migration\n\n"
        "class MigratedSecret(Document):\n"
        "    label: str\n"
        "    secret_note: Annotated[str, Encrypted(AesGcm256())]\n"
        "    class Settings:\n"
        '        name = "migrated_secrets"\n\n'
        "class Forward:\n"
        "    @free_fall_migration(document_models=[MigratedSecret])\n"
        "    async def seed_two(self, session):\n"
        '        await MigratedSecret(label="m2", secret_note="classified-99").insert(session=session)\n',
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        f'[tool.beanie.migrations]\nkeys = "{b64}"\n',
        encoding="utf-8",
    )
    with contextlib.chdir(tmp_path):
        toml_ignored = CliRunner().invoke(
            cli,
            [
                "migrations",
                "run",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--out",
                str(mig_dir),
                "--no-use-transaction",
            ],
        )
        assert toml_ignored.exit_code == 1
        assert "keys" in toml_ignored.output.lower()

        with_env = CliRunner(env={"BEANIE_KEYS": b64}).invoke(
            cli,
            [
                "migrations",
                "run",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--out",
                str(mig_dir),
                "--no-use-transaction",
            ],
        )
        assert with_env.exit_code == 0, with_env.output
    stored_two = sync_database["migrated_secrets"].find_one({"label": "m2"})
    assert stored_two is not None
    assert isinstance(stored_two["secret_note"], bytes)
    assert b"classified-99" not in stored_two["secret_note"]

    # Third migration using --keys-env CUSTOM_MIG_KEYS.
    (mig_dir / "20260103_third_encrypted.py").write_text(
        "from typing import Annotated\n"
        "from beanie import Document\n"
        "from beanie.fields import AesGcm256, Encrypted\n"
        "from beanie.migrations import free_fall_migration\n\n"
        "class MigratedSecret(Document):\n"
        "    label: str\n"
        "    secret_note: Annotated[str, Encrypted(AesGcm256())]\n"
        "    class Settings:\n"
        '        name = "migrated_secrets"\n\n'
        "class Forward:\n"
        "    @free_fall_migration(document_models=[MigratedSecret])\n"
        "    async def seed_three(self, session):\n"
        '        await MigratedSecret(label="m3", secret_note="classified-77").insert(session=session)\n',
        encoding="utf-8",
    )
    with_keys_env = CliRunner(env={"CUSTOM_MIG_KEYS": b64}).invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--out",
            str(mig_dir),
            "--no-use-transaction",
            "--keys-env",
            "CUSTOM_MIG_KEYS",
        ],
    )
    assert with_keys_env.exit_code == 0, with_keys_env.output
    stored_three = sync_database["migrated_secrets"].find_one({"label": "m3"})
    assert stored_three is not None
    assert isinstance(stored_three["secret_note"], bytes)
    assert b"classified-77" not in stored_three["secret_note"]

    # Fourth migration using @iterative_migration + --allow-index-dropping with --keys-file.
    (mig_dir / "20260104_iterative_encrypted.py").write_text(
        "from typing import Annotated\n"
        "from beanie import Document\n"
        "from beanie.fields import AesGcm256, Encrypted\n"
        "from beanie.migrations import iterative_migration\n\n"
        "class MigratedSecretV1(Document):\n"
        "    label: str\n"
        "    secret_note: Annotated[str, Encrypted(AesGcm256(), key='shared_note')]\n"
        "    class Settings:\n"
        '        name = "migrated_iter_secrets"\n\n'
        "class MigratedSecretV2(Document):\n"
        "    label: str\n"
        "    secret_note: Annotated[str, Encrypted(AesGcm256(), key='shared_note')]\n"
        "    migrated: bool = True\n"
        "    class Settings:\n"
        '        name = "migrated_iter_secrets"\n\n'
        "class Forward:\n"
        "    @iterative_migration()\n"
        "    async def upgrade(\n"
        "        self, input_document: MigratedSecretV1, output_document: MigratedSecretV2\n"
        "    ) -> None:\n"
        "        output_document.migrated = True\n",
        encoding="utf-8",
    )
    no_keys_iter = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--out",
            str(mig_dir),
            "--no-use-transaction",
            "--allow-index-dropping",
        ],
    )
    assert no_keys_iter.exit_code == 1
    assert "keys" in no_keys_iter.output.lower()

    with_iter = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--out",
            str(mig_dir),
            "--no-use-transaction",
            "--allow-index-dropping",
            "--keys-file",
            str(key_file),
        ],
    )
    assert with_iter.exit_code == 0, with_iter.output
