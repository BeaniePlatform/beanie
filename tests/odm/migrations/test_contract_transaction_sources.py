"""Contract tests for `use_transaction` sources, precedence, and CLI flags."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import MongoClient
from pymongo.database import Database

from beanie.exceptions import MigrationSettingsError
from beanie.executors.cli import cli
from beanie.executors.migrate import MigrationSettings
from tests.support.database import (
    DSN_VARIABLE,
    REQUIRE_REPLICA_SET_VARIABLE,
    is_replica_set_reply,
    server_dsn,
    unique_database_name,
)
from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    run_python,
    run_python_json,
)
from tests.support.requirements import unmet

pytestmark = pytest.mark.contract

ENV_NAMES = (
    "BEANIE_USE_TRANSACTION",
    "BEANIE_URI",
    "BEANIE_CONNECTION_URI",
    "BEANIE_CONNECTION_STRING",
    "BEANIE_MONGODB_DSN",
    "BEANIE_MONGODB_URI",
    "BEANIE_DB",
    "BEANIE_DB_NAME",
    "BEANIE_DATABASE_NAME",
    "BEANIE_PATH",
)

OBSERVE_TX_MIGRATION = """
from beanie import Document
from beanie.migrations import free_fall_migration


class TxObservation(Document):
    in_transaction: bool

    class Settings:
        name = "tx_observations"


class Forward:
    @free_fall_migration(document_models=[TxObservation])
    async def observe_transaction(self, session):
        await TxObservation(
            in_transaction=bool(session.in_transaction)
        ).insert(session=session)
"""


@pytest.fixture(autouse=True)
def clear_beanie_env(monkeypatch: Any) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sync_database() -> Iterator[Database[Any]]:
    client: MongoClient[Any] = MongoClient(server_dsn())
    name = unique_database_name("mig_tx_src")
    client.drop_database(name)
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


def _require_sync_replica_set(database: Database[Any]) -> None:
    if is_replica_set_reply(database.client.admin.command("hello")):
        return
    unmet(
        REQUIRE_REPLICA_SET_VARIABLE,
        "the test server is not a replica set, the test needs one "
        f"(set {DSN_VARIABLE} to a replica set)",
        "the server is not a replica set (start mongod with --replSet and "
        "run rs.initiate)",
    )


def _base(tmp_path: Path) -> dict[str, Any]:
    return {
        "connection_string": server_dsn(),
        "database": "shop",
        "out": str(tmp_path),
    }


def _write_toml(directory: Path, value: str) -> None:
    (directory / "pyproject.toml").write_text(
        f"[tool.beanie.migrations]\nuse_transaction = {value}\n",
        encoding="utf-8",
    )


def _child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = environment_without_coverage()
    for name in ENV_NAMES:
        env.pop(name, None)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    if extra:
        env.update(extra)
    return env


def _run_json(
    tmp_path: Path, code: str, env_extra: dict[str, str] | None = None
) -> Any:
    return run_python_json(
        code,
        cwd=tmp_path,
        env=_child_env(env_extra),
        isolated=False,
    )


def _write_observer_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "20240101000001_observe.py").write_text(
        OBSERVE_TX_MIGRATION,
        encoding="utf-8",
    )
    return folder


def _run_cli_in_folder(
    tmp_path: Path,
    database: Database[Any],
    folder: Path,
    *extra_args: str,
    env_extra: dict[str, str] | None = None,
) -> Any:
    cli_args = [
        "migrations",
        "run",
        "--connection-string",
        server_dsn(),
        "--database",
        database.name,
        "--out",
        str(folder),
        *extra_args,
    ]
    return run_python(
        "import sys; from beanie.executors.cli import cli; cli.main(sys.argv[1:])",
        args=cli_args,
        cwd=tmp_path,
        env=_child_env(env_extra),
        isolated=False,
    )


def _observed_transactions(database: Database[Any]) -> list[bool]:
    return [
        row["in_transaction"]
        for row in database["tx_observations"].find({}, sort=[("_id", 1)])
    ]


def test_default_is_true(tmp_path: Path) -> None:
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"use_transaction": settings.use_transaction}}))
""",
    )
    assert result == {"use_transaction": True}


def test_the_option_false_is_kept(tmp_path: Path) -> None:
    assert (
        MigrationSettings(
            **_base(tmp_path), use_transaction=False
        ).use_transaction
        is False
    )


def test_the_option_true_is_kept(tmp_path: Path) -> None:
    assert (
        MigrationSettings(
            **_base(tmp_path), use_transaction=True
        ).use_transaction
        is True
    )


@pytest.mark.parametrize("text", ["false", "0", "no", "off", "FALSE"])
def test_the_variable_turns_it_off(
    monkeypatch: Any, tmp_path: Path, text: str
) -> None:
    monkeypatch.setenv("BEANIE_USE_TRANSACTION", text)
    assert MigrationSettings(**_base(tmp_path)).use_transaction is False


@pytest.mark.parametrize("text", ["true", "1", "yes", "on"])
def test_the_variable_turns_it_on(tmp_path: Path, text: str) -> None:
    _write_toml(tmp_path, "false")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"use_transaction": settings.use_transaction}}))
""",
        env_extra={"BEANIE_USE_TRANSACTION": text},
    )
    assert result == {"use_transaction": True}


def test_an_empty_variable_counts_as_not_set(tmp_path: Path) -> None:
    _write_toml(tmp_path, "false")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"use_transaction": settings.use_transaction}}))
""",
        env_extra={"BEANIE_USE_TRANSACTION": ""},
    )
    assert result == {"use_transaction": False}


def test_the_toml_key_turns_it_off(tmp_path: Path) -> None:
    _write_toml(tmp_path, "false")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"use_transaction": settings.use_transaction}}))
""",
    )
    assert result == {"use_transaction": False}


def test_the_toml_key_true_with_the_default_is_true(tmp_path: Path) -> None:
    _write_toml(tmp_path, "true")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"use_transaction": settings.use_transaction}}))
""",
    )
    assert result == {"use_transaction": True}


def test_the_variable_wins_over_toml(tmp_path: Path) -> None:
    _write_toml(tmp_path, "true")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"use_transaction": settings.use_transaction}}))
""",
        env_extra={"BEANIE_USE_TRANSACTION": "false"},
    )
    assert result == {"use_transaction": False}


def test_the_option_wins_over_the_variable_and_toml(tmp_path: Path) -> None:
    _write_toml(tmp_path, "false")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r},
    database="shop",
    out={str(tmp_path)!r},
    use_transaction=True,
)
print(json.dumps({{"use_transaction": settings.use_transaction}}))
""",
        env_extra={"BEANIE_USE_TRANSACTION": "false"},
    )
    assert result == {"use_transaction": True}


def test_a_wrong_variable_names_the_variable(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEANIE_USE_TRANSACTION", "maybe")
    with pytest.raises(MigrationSettingsError) as caught:
        MigrationSettings(**_base(tmp_path))
    assert "BEANIE_USE_TRANSACTION" in str(caught.value)
    assert "maybe" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "true or false" in caught.value.beanie_hint
    assert "--use-transaction" in caught.value.beanie_hint


def test_a_wrong_toml_value_names_the_key(tmp_path: Path) -> None:
    _write_toml(tmp_path, '"sometimes"')
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.exceptions import MigrationSettingsError
from beanie.executors.migrate import MigrationSettings

try:
    MigrationSettings(
        connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
    )
except MigrationSettingsError as error:
    print(json.dumps({{"message": str(error), "hint": error.beanie_hint}}))
else:
    raise AssertionError("MigrationSettingsError was not raised")
""",
    )
    assert "use_transaction" in result["message"]
    assert "pyproject.toml" in result["message"]
    assert "true or false" in result["hint"]
    assert "--use-transaction" in result["hint"]


def test_cli_without_the_flag_reads_the_variable(
    monkeypatch: Any,
    tmp_path: Path,
    sync_database: Database[Any],
) -> None:
    folder = _write_observer_folder(tmp_path)
    monkeypatch.setenv("BEANIE_USE_TRANSACTION", "false")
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
        ],
    )
    assert result.exit_code == 0, result.output
    assert _observed_transactions(sync_database) == [False]


def test_cli_without_the_flag_reads_toml(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    folder = _write_observer_folder(tmp_path)
    _write_toml(tmp_path, "false")
    done = _run_cli_in_folder(tmp_path, sync_database, folder)
    assert done.returncode == 0, done.stderr
    assert _observed_transactions(sync_database) == [False]


@pytest.mark.replica_set
def test_cli_without_the_flag_and_sources_is_true(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    _require_sync_replica_set(sync_database)
    folder = _write_observer_folder(tmp_path)
    done = _run_cli_in_folder(tmp_path, sync_database, folder)
    assert done.returncode == 0, done.stderr
    assert _observed_transactions(sync_database) == [True]


@pytest.mark.replica_set
def test_cli_flag_wins_over_the_variable(
    monkeypatch: Any,
    tmp_path: Path,
    sync_database: Database[Any],
) -> None:
    _require_sync_replica_set(sync_database)
    folder = _write_observer_folder(tmp_path)
    monkeypatch.setenv("BEANIE_USE_TRANSACTION", "false")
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
            "--use-transaction",
        ],
    )
    assert result.exit_code == 0, result.output
    assert _observed_transactions(sync_database) == [True]


def test_cli_no_flag_wins_over_toml(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    folder = _write_observer_folder(tmp_path)
    _write_toml(tmp_path, "true")
    done = _run_cli_in_folder(
        tmp_path, sync_database, folder, "--no-use-transaction"
    )
    assert done.returncode == 0, done.stderr
    assert _observed_transactions(sync_database) == [False]


def test_cli_wrong_variable_is_a_usage_error(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEANIE_USE_TRANSACTION", "maybe")
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            "shop",
            "--out",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "BEANIE_USE_TRANSACTION" in result.output


def test_the_help_names_the_three_sources() -> None:
    result = CliRunner().invoke(cli, ["migrations", "run", "--help"])
    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())
    assert "--use-transaction" in text
    assert "--no-use-transaction" in text
    assert "BEANIE_USE_TRANSACTION" in text
    assert "pyproject.toml" in text
