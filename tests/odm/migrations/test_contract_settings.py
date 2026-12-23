"""Contract tests for `MigrationSettings` sources, parsing, precedence, and CLI flags."""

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
from beanie.migrations import RunningDirections
from tests.support.database import (
    dsn_with_database,
    server_dsn,
    unique_database_name,
)
from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    run_python_json,
)
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.contract

ENV_NAMES = (
    "BEANIE_URI",
    "BEANIE_CONNECTION_URI",
    "BEANIE_CONNECTION_STRING",
    "BEANIE_MONGODB_DSN",
    "BEANIE_MONGODB_URI",
    "BEANIE_DB",
    "BEANIE_DB_NAME",
    "BEANIE_DATABASE_NAME",
    "BEANIE_OUT",
    "BEANIE_PATH",
    "BEANIE_DISTANCE",
    "BEANIE_DIRECTION",
    "BEANIE_ALLOW_INDEX_DROPPING",
)

NO_INDEX_MIGRATION = """
from beanie import Document
from beanie.migrations import free_fall_migration


class SettingsNote(Document):
    title: str

    class Settings:
        name = "settings_notes"


class Forward:
    @free_fall_migration(document_models=[SettingsNote])
    async def keep_rows(self, session):
        pass
"""


@pytest.fixture(autouse=True)
def clear_beanie_env(monkeypatch: Any) -> None:
    """Clear all migration environment variables for each test."""
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sync_database() -> Iterator[Database[Any]]:
    client: MongoClient[Any] = MongoClient(server_dsn())
    name = unique_database_name("mig_settings")
    client.drop_database(name)
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


def _required(tmp_path: Path) -> dict[str, Any]:
    return {
        "connection_string": server_dsn(),
        "database": "shop",
        "out": str(tmp_path),
    }


def _write_toml(directory: Path, body: str) -> None:
    (directory / "pyproject.toml").write_text(
        "[tool.beanie.migrations]\n" + body,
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


@pytest.mark.parametrize(
    "text", ["false", "False", "FALSE", "0", "no", "No", "off", " false "]
)
def test_a_false_in_the_environment_is_false(
    monkeypatch: Any, tmp_path: Path, text: str
) -> None:
    monkeypatch.setenv("BEANIE_ALLOW_INDEX_DROPPING", text)
    assert (
        MigrationSettings(**_required(tmp_path)).allow_index_dropping is False
    )


@pytest.mark.parametrize(
    "text", ["true", "True", "TRUE", "1", "yes", "Yes", "on", " true "]
)
def test_a_true_in_the_environment_is_true(
    monkeypatch: Any, tmp_path: Path, text: str
) -> None:
    monkeypatch.setenv("BEANIE_ALLOW_INDEX_DROPPING", text)
    assert (
        MigrationSettings(**_required(tmp_path)).allow_index_dropping is True
    )


def test_an_empty_environment_value_counts_as_not_set(tmp_path: Path) -> None:
    _write_toml(tmp_path, "allow_index_dropping = true\n")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"allow_index_dropping": settings.allow_index_dropping}}))
""",
        env_extra={"BEANIE_ALLOW_INDEX_DROPPING": ""},
    )
    assert result == {"allow_index_dropping": True}


def test_a_value_that_is_not_a_boolean_is_an_error_that_names_the_variable(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEANIE_ALLOW_INDEX_DROPPING", "maybe")
    with pytest.raises(
        MigrationSettingsError,
        match="BEANIE_ALLOW_INDEX_DROPPING",
    ) as caught:
        MigrationSettings(**_required(tmp_path))
    assert caught.value.beanie_hint is not None
    assert "true or false" in caught.value.beanie_hint


def test_allow_index_dropping_is_off_when_nothing_says_otherwise(
    tmp_path: Path,
) -> None:
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"allow_index_dropping": settings.allow_index_dropping}}))
""",
    )
    assert result == {"allow_index_dropping": False}


def test_a_false_in_pyproject_is_false(tmp_path: Path) -> None:
    _write_toml(tmp_path, "allow_index_dropping = false\n")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"allow_index_dropping": settings.allow_index_dropping}}))
""",
    )
    assert result == {"allow_index_dropping": False}


def test_a_text_false_in_pyproject_is_false_too(tmp_path: Path) -> None:
    _write_toml(tmp_path, 'allow_index_dropping = "false"\n')
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"allow_index_dropping": settings.allow_index_dropping}}))
""",
    )
    assert result == {"allow_index_dropping": False}


def test_a_given_false_beats_a_true_from_the_environment(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEANIE_ALLOW_INDEX_DROPPING", "true")
    settings = MigrationSettings(
        **_required(tmp_path), allow_index_dropping=False
    )
    assert settings.allow_index_dropping is False


def test_a_given_true_beats_a_false_from_the_environment(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEANIE_ALLOW_INDEX_DROPPING", "false")
    settings = MigrationSettings(
        **_required(tmp_path), allow_index_dropping=True
    )
    assert settings.allow_index_dropping is True


def test_the_environment_beats_pyproject(tmp_path: Path) -> None:
    _write_toml(tmp_path, "allow_index_dropping = true\n")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"allow_index_dropping": settings.allow_index_dropping}}))
""",
        env_extra={"BEANIE_ALLOW_INDEX_DROPPING": "false"},
    )
    assert result == {"allow_index_dropping": False}


@pytest.mark.parametrize("missing", ["connection_string", "database", "out"])
def test_a_missing_required_value_is_an_error_that_says_where_to_set_it(
    tmp_path: Path, missing: str
) -> None:
    given = {k: v for k, v in _required(tmp_path).items() if k != missing}
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.exceptions import MigrationSettingsError
from beanie.executors.migrate import MigrationSettings

try:
    MigrationSettings(**{given!r})
except MigrationSettingsError as error:
    print(json.dumps({{"message": str(error), "hint": error.beanie_hint}}))
else:
    raise AssertionError("MigrationSettingsError was not raised")
""",
    )
    message = result["message"]
    assert missing in message
    assert "pyproject.toml" in message
    assert "None" not in message.replace("NoneType", "")
    assert "environment variable" in result["hint"]
    assert "--out" in result["hint"]


def test_the_message_for_the_uri_names_the_variable_and_the_option(
    tmp_path: Path,
) -> None:
    given = {
        k: v
        for k, v in _required(tmp_path).items()
        if k != "connection_string"
    }
    with pytest.raises(MigrationSettingsError) as caught:
        MigrationSettings(**given)
    assert "BEANIE_URI" in str(caught.value)
    assert "--connection-string" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "environment variable" in caught.value.beanie_hint
    assert "--out" in caught.value.beanie_hint


def test_values_come_from_the_environment_and_pyproject(
    tmp_path: Path,
) -> None:
    env_uri = dsn_with_database("from_env")
    _write_toml(tmp_path, 'database = "from_toml"\nout = "from_toml_path"\n')
    result = _run_json(
        tmp_path,
        """
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings()
print(json.dumps({
    "connection_string": settings.connection_string,
    "database": settings.database,
    "out": str(settings.out),
}))
""",
        env_extra={"BEANIE_URI": env_uri, "BEANIE_DB": "from_env"},
    )
    assert result == {
        "connection_string": env_uri,
        "database": "from_env",
        "out": "from_toml_path",
    }


def test_distance_is_a_number(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setenv("BEANIE_DISTANCE", "3")
    assert MigrationSettings(**_required(tmp_path)).distance == 3


def test_a_distance_that_is_not_a_number_is_an_error_that_names_it(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEANIE_DISTANCE", "three")
    with pytest.raises(
        MigrationSettingsError, match="BEANIE_DISTANCE"
    ) as caught:
        MigrationSettings(**_required(tmp_path))
    assert caught.value.beanie_hint is not None
    assert "whole number" in caught.value.beanie_hint


def test_a_given_zero_distance_beats_the_environment(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEANIE_DISTANCE", "5")
    assert MigrationSettings(**_required(tmp_path), distance=0).distance == 0


def test_get_from_toml_returns_none_without_a_pyproject_file(
    tmp_path: Path,
) -> None:
    result = _run_json(
        tmp_path,
        """
import json
from beanie.executors.migrate import MigrationSettings

print(json.dumps({"value": MigrationSettings.get_from_toml("connection_string")}))
""",
    )
    assert result == {"value": None}


def test_get_from_toml_reads_the_tool_beanie_migrations_table(
    tmp_path: Path,
) -> None:
    toml_uri = dsn_with_database("from_toml")
    _write_toml(tmp_path, f'connection_string = "{toml_uri}"\n')
    result = _run_json(
        tmp_path,
        """
import json
from beanie.executors.migrate import MigrationSettings

print(json.dumps({"value": MigrationSettings.get_from_toml("connection_string")}))
""",
    )
    assert result == {"value": toml_uri}


def test_get_from_toml_returns_none_for_an_undeclared_field(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.other]\nx = 1\n", encoding="utf-8"
    )
    result = _run_json(
        tmp_path,
        """
import json
from beanie.executors.migrate import MigrationSettings

print(json.dumps({"value": MigrationSettings.get_from_toml("connection_string")}))
""",
    )
    assert result == {"value": None}


def test_init_prefers_explicit_kwarg_over_env_and_toml(tmp_path: Path) -> None:
    env_uri = dsn_with_database("from_env")
    toml_uri = dsn_with_database("from_toml")
    kwarg_uri = dsn_with_database("from_kwarg")
    _write_toml(tmp_path, f'connection_string = "{toml_uri}"\n')
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={kwarg_uri!r}, database="db", out={str(tmp_path)!r}
)
print(json.dumps({{"connection_string": settings.connection_string}}))
""",
        env_extra={"BEANIE_URI": env_uri},
    )
    assert result == {"connection_string": kwarg_uri}


def test_init_falls_back_from_env_to_toml(tmp_path: Path) -> None:
    _write_toml(tmp_path, 'database = "toml_db"\n')
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(connection_string={dsn!r}, out={str(tmp_path)!r})
print(json.dumps({{"database": settings.database}}))
""",
    )
    assert result == {"database": "toml_db"}


def test_init_distance_defaults_to_zero(tmp_path: Path) -> None:
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

settings = MigrationSettings(
    connection_string={dsn!r}, database="db", out={str(tmp_path)!r}
)
print(json.dumps({{"distance": settings.distance}}))
""",
    )
    assert result == {"distance": 0}


def test_the_command_without_a_uri_is_a_usage_error_not_a_traceback(
    tmp_path: Path,
) -> None:
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--database",
            "shop",
            "--out",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "connection_string" in result.output
    assert "Traceback" not in result.output


def _prepare_indexed_folder(
    tmp_path: Path, sync_database: Database[Any]
) -> Path:
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "20240101000001_keep.py").write_text(
        NO_INDEX_MIGRATION, encoding="utf-8"
    )
    sync_database["settings_notes"].insert_one({"title": "first"})
    sync_database["settings_notes"].create_index("title")
    return folder


def _run_cli(sync_database: Database[Any], folder: Path, *extra: str) -> Any:
    return CliRunner().invoke(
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
            *extra,
        ],
    )


def test_forbid_index_dropping_beats_the_environment(
    monkeypatch: Any,
    tmp_path: Path,
    sync_database: Database[Any],
) -> None:
    folder = _prepare_indexed_folder(tmp_path, sync_database)
    monkeypatch.setenv("BEANIE_ALLOW_INDEX_DROPPING", "true")
    result = _run_cli(sync_database, folder, "--forbid-index-dropping")
    assert result.exit_code == 0, result.output
    assert set(sync_database["settings_notes"].index_information()) == {
        "_id_",
        "title_1",
    }


def test_allow_index_dropping_beats_the_environment(
    monkeypatch: Any,
    tmp_path: Path,
    sync_database: Database[Any],
) -> None:
    folder = _prepare_indexed_folder(tmp_path, sync_database)
    monkeypatch.setenv("BEANIE_ALLOW_INDEX_DROPPING", "false")
    result = _run_cli(sync_database, folder, "--allow-index-dropping")
    assert result.exit_code == 0, result.output
    assert set(sync_database["settings_notes"].index_information()) == {"_id_"}


def test_without_the_flag_the_environment_decides(
    monkeypatch: Any,
    tmp_path: Path,
    sync_database: Database[Any],
) -> None:
    folder = _prepare_indexed_folder(tmp_path, sync_database)
    monkeypatch.setenv("BEANIE_ALLOW_INDEX_DROPPING", "true")
    result = _run_cli(sync_database, folder)
    assert result.exit_code == 0, result.output
    assert set(sync_database["settings_notes"].index_information()) == {"_id_"}


@pytest.mark.parametrize("bad_distance", [True, False, 1.9, 1.0])
def test_bool_and_float_distance_are_refused(
    tmp_path: Path, bad_distance: Any
) -> None:
    with pytest.raises(MigrationSettingsError) as caught:
        MigrationSettings(**_required(tmp_path), distance=bad_distance)

    assert "must be a whole number" in str(caught.value)
    assert repr(bad_distance) in str(caught.value)
    assert caught.value.beanie_hint == "Give a whole number, for example 1."


@pytest.mark.parametrize(
    "toml_value,expected_repr",
    [("true", "True"), ("false", "False"), ("1.9", "1.9"), ("1.0", "1.0")],
)
def test_bool_and_float_distance_in_pyproject_are_refused(
    tmp_path: Path, toml_value: str, expected_repr: str
) -> None:
    _write_toml(tmp_path, f"distance = {toml_value}\n")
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
    assert "must be a whole number" in result["message"]
    assert expected_repr in result["message"]
    assert "pyproject.toml" in result["message"]
    assert result["hint"] == "Give a whole number, for example 1."


@pytest.mark.parametrize(
    "flag,expected_text",
    [
        ("--distance", "must be a whole number"),
        ("--connection-string", "connection_string is not set"),
        ("--database", "database is not set"),
        ("--out", "out is not set"),
    ],
)
def test_explicit_empty_cli_option_does_not_fall_back_to_environment(
    monkeypatch: Any,
    tmp_path: Path,
    sync_database: Database[Any],
    flag: str,
    expected_text: str,
) -> None:
    folder = _prepare_indexed_folder(tmp_path, sync_database)
    monkeypatch.setenv("BEANIE_URI", server_dsn())
    monkeypatch.setenv("BEANIE_DB", sync_database.name)
    monkeypatch.setenv("BEANIE_PATH", str(folder))
    monkeypatch.setenv("BEANIE_DISTANCE", "1")

    result = CliRunner().invoke(
        cli,
        ["migrations", "run", flag, "", "--no-use-transaction"],
    )

    assert result.exit_code == 2, result.output
    assert expected_text in result.output
    assert "Traceback" not in result.output
    assert sync_database["migrations_log"].count_documents({}) == 0


def test_forward_flag_beats_backward_in_environment(
    monkeypatch: Any,
    tmp_path: Path,
    sync_database: Database[Any],
) -> None:
    folder = _prepare_indexed_folder(tmp_path, sync_database)
    monkeypatch.setenv("BEANIE_DIRECTION", "BACKWARD")
    result = _run_cli(sync_database, folder, "--forward")
    assert result.exit_code == 0, result.output
    entries = list(sync_database["migrations_log"].find({"is_current": True}))
    assert [entry["name"] for entry in entries] == ["20240101000001_keep.py"]


@pytest.mark.parametrize("bad_distance", [-1, -50, "-1"])
def test_negative_distance_is_refused_at_settings_construction(
    tmp_path: Path, bad_distance: Any
) -> None:
    with pytest.raises(MigrationSettingsError) as caught:
        MigrationSettings(**_required(tmp_path), distance=bad_distance)

    assert "0" in str(caught.value)
    assert "positive" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "--distance 1" in caught.value.beanie_hint


def test_negative_distance_in_environment_is_refused_at_settings_construction(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEANIE_DISTANCE", "-3")
    with pytest.raises(MigrationSettingsError) as caught:
        MigrationSettings(**_required(tmp_path))

    assert "0" in str(caught.value)
    assert "positive" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "--distance 1" in caught.value.beanie_hint


def test_negative_distance_in_pyproject_is_refused_at_settings_construction(
    tmp_path: Path,
) -> None:
    _write_toml(tmp_path, "distance = -2\n")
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
    assert "0" in result["message"]
    assert "positive" in result["message"]
    assert "--distance 1" in result["hint"]


@pytest.mark.parametrize("bad_direction", ["SIDEWAYS", "", 5])
def test_invalid_direction_is_refused_at_settings_construction(
    tmp_path: Path, bad_direction: Any
) -> None:
    with pytest.raises(MigrationSettingsError) as caught:
        MigrationSettings(**_required(tmp_path), direction=bad_direction)

    assert "FORWARD" in str(caught.value)
    assert "BACKWARD" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "--forward" in caught.value.beanie_hint
    assert "--backward" in caught.value.beanie_hint


def test_invalid_direction_in_environment_is_refused_at_settings_construction(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEANIE_DIRECTION", "SIDEWAYS")
    with pytest.raises(MigrationSettingsError) as caught:
        MigrationSettings(**_required(tmp_path))

    assert "FORWARD" in str(caught.value)
    assert "BACKWARD" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "--forward" in caught.value.beanie_hint


def test_invalid_direction_in_pyproject_is_refused_at_settings_construction(
    tmp_path: Path,
) -> None:
    _write_toml(tmp_path, 'direction = "SIDEWAYS"\n')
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
    assert "FORWARD" in result["message"]
    assert "BACKWARD" in result["message"]
    assert "--forward" in result["hint"]


def test_direction_string_is_normalized_to_running_directions_at_construction(
    tmp_path: Path,
) -> None:
    settings = MigrationSettings(**_required(tmp_path), direction="BACKWARD")
    assert isinstance(settings.direction, RunningDirections)
    assert settings.direction is RunningDirections.BACKWARD


@pytest.mark.parametrize(
    "cli_args,env_extra,expected_text",
    [
        (["--distance", "-1"], {}, "positive"),
        ([], {"BEANIE_DIRECTION": "SIDEWAYS"}, "FORWARD"),
    ],
)
def test_invalid_distance_and_direction_cli_exit_with_usage_error(
    monkeypatch: Any,
    tmp_path: Path,
    cli_args: list[str],
    env_extra: dict[str, str],
    expected_text: str,
) -> None:
    for key, value in env_extra.items():
        monkeypatch.setenv(key, value)
    db_name = unique_database_name("mig_bad_settings")
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            closed_dsn(db_name, timeout_ms=500),
            "--database",
            db_name,
            "--out",
            str(tmp_path),
            *cli_args,
        ],
    )
    assert result.exit_code == 2, result.output
    assert expected_text in result.output
    assert "Traceback" not in result.output


def test_beanie_out_environment_variable_sets_out_and_explicit_option_beats_it(
    tmp_path: Path,
) -> None:
    env_dir = tmp_path / "from_env"
    explicit_dir = tmp_path / "from_option"
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

from_env = MigrationSettings(connection_string={dsn!r}, database="shop")
from_option = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(explicit_dir)!r}
)
print(json.dumps({{
    "from_env": str(from_env.out),
    "from_option": str(from_option.out),
}}))
""",
        env_extra={"BEANIE_OUT": str(env_dir)},
    )
    assert result == {
        "from_env": str(env_dir),
        "from_option": str(explicit_dir),
    }


def test_beanie_out_beats_beanie_path_and_empty_beanie_out_falls_back(
    monkeypatch: Any, tmp_path: Path
) -> None:
    out_dir = tmp_path / "out_dir"
    path_dir = tmp_path / "path_dir"
    monkeypatch.setenv("BEANIE_OUT", str(out_dir))
    monkeypatch.setenv("BEANIE_PATH", str(path_dir))

    preferred = MigrationSettings(
        connection_string=server_dsn(), database="shop"
    )
    assert preferred.out == out_dir

    monkeypatch.setenv("BEANIE_OUT", "")
    fallback = MigrationSettings(
        connection_string=server_dsn(), database="shop"
    )
    assert fallback.out == path_dir
