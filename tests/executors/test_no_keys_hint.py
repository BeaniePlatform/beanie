"""A start without keys raises `NoKeysError`; the commands that read keys from
the command line (`beanie admin`, `beanie mcp`, `beanie migrations run`) add
the forms of the command line to the hint."""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path
from typing import Annotated, Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie import Document
from beanie.exceptions import InitError, NoKeysError
from beanie.executors.cli import cli
from beanie.fields import AesGcm256, Encrypted
from tests.support.database import init, server_dsn

pytestmark = pytest.mark.scenario

pytest.importorskip("cryptography")

CLI_FORMS = ("--keys-file", "--keys-env", "BEANIE_KEYS")


class HintVault(Document):
    label: str
    note: Annotated[str, Encrypted(AesGcm256())]

    class Settings:
        name = "hint_vault"


def _models(folder: Path) -> str:
    name = f"hint_models_{uuid.uuid4().hex[:8]}"
    (folder / f"{name}.py").write_text(
        "from typing import Annotated\n"
        "from beanie import Document\n"
        "from beanie.fields import AesGcm256, Encrypted\n\n"
        "class HintRecord(Document):\n"
        "    label: str\n"
        "    note: Annotated[str, Encrypted(AesGcm256())]\n"
        "    class Settings:\n"
        '        name = "hint_records"\n',
        encoding="utf-8",
    )
    return name


async def test_init_beanie_without_keys_raises_no_keys_error() -> None:
    with pytest.raises(NoKeysError) as caught:
        async with init(HintVault, skip_indexes=True):
            pass
    assert isinstance(caught.value, InitError)
    assert "HintVault" in caught.value.message
    assert caught.value.beanie_hint is not None
    assert "keys=Keys(" in caught.value.beanie_hint
    for form in CLI_FORMS:
        assert form not in caught.value.beanie_hint


def test_admin_without_keys_names_the_command_line_forms(
    sync_database: Database[Any],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    pytest.importorskip("fastapi")
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    name = _models(tmp_path)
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
                name,
            ],
        )
    assert result.exit_code == 1
    for form in CLI_FORMS:
        assert form in result.output


def test_mcp_without_keys_names_the_command_line_forms(
    sync_database: Database[Any],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    pytest.importorskip("mcp")
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    name = _models(tmp_path)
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
                name,
                "--run",
                "local",
                "--transport",
                "stdio",
            ],
        )
    assert result.exit_code == 1
    for form in CLI_FORMS:
        assert form in result.output


def test_migrations_without_keys_name_the_command_line_forms(
    sync_database: Database[Any],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "20260101_seed.py").write_text(
        "from typing import Annotated\n"
        "from beanie import Document\n"
        "from beanie.fields import AesGcm256, Encrypted\n"
        "from beanie.migrations import free_fall_migration\n\n"
        "class HintSeed(Document):\n"
        "    label: str\n"
        "    note: Annotated[str, Encrypted(AesGcm256())]\n"
        "    class Settings:\n"
        '        name = "hint_seed"\n\n'
        "class Forward:\n"
        "    @free_fall_migration(document_models=[HintSeed])\n"
        "    async def seed(self, session):\n"
        '        await HintSeed(label="a", note="b").insert(session=session)\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--out",
            str(folder),
            "--no-use-transaction",
        ],
    )
    assert result.exit_code == 1
    for form in CLI_FORMS:
        assert form in result.output
