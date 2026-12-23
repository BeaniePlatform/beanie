"""Feature tests for the `beanie embedding-worker` Click CLI command."""

import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from click.testing import CliRunner, Result
from pymongo import MongoClient

from beanie import Document, embedding_worker
from beanie._odm.fields import VectorIndex
from beanie.embedding_worker import TOKEN_COLLECTION
from beanie.executors.cli import cli
from tests.support.database import (
    dsn_with_database,
    server_dsn,
    unique_database_name,
)
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()


class IndexedCliArticle(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="cli_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
            )
        ]


class PlainCliArticle(Document):
    description: str | None = None


class TransientFailingEmbedder:
    """Embedder that counts calls and fails transiently with TimeoutError."""

    def __init__(self) -> None:
        self.calls = 0

    def reset(self) -> None:
        self.calls = 0

    async def embed_documents(
        self,
        documents: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> Any:
        self.calls += 1
        raise TimeoutError("provider timed out")

    async def embed_query(
        self,
        query: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> Any:
        raise AssertionError("embed_query should not be called")


RETRYING_EMBEDDER = TransientFailingEmbedder()


class RetryingCliArticle(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="retry_cli_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=RETRYING_EMBEDDER,
                on_overflow="truncate",
            )
        ]


class NotADocument:
    pass


INDEXED_MODEL = f"{__name__}:IndexedCliArticle"
PLAIN_MODEL = f"{__name__}:PlainCliArticle"
RETRYING_MODEL = f"{__name__}:RetryingCliArticle"
FAST = ["--connect-timeout-ms", "2000"]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: Any) -> None:
    for name in (
        "BEANIE_URI",
        "BEANIE_CONNECTION_URI",
        "BEANIE_CONNECTION_STRING",
        "BEANIE_MONGODB_DSN",
        "BEANIE_MONGODB_URI",
        "BEANIE_DB",
        "BEANIE_DB_NAME",
        "BEANIE_DATABASE_NAME",
        "MY_URI",
    ):
        monkeypatch.delenv(name, raising=False)


def _run(*argv: str) -> Result:
    return CliRunner().invoke(cli, ["embedding-worker", *argv])


def _clean_failure(result: Result, *words: str) -> None:
    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    for word in words:
        assert word in result.output


def _dsn_without_database() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="/"))


@contextmanager
def _held_lease_database() -> Iterator[tuple[str, str]]:
    """Create a unique database with an active lease for IndexedCliArticle,
    so the CLI connects to real MongoDB and stops immediately with
    EmbeddingWorkerRunningError + hint."""
    db_name = unique_database_name("cli")
    lease_id = f"{IndexedCliArticle.__name__}:lease"
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        client[db_name][TOKEN_COLLECTION].insert_one(
            {
                "_id": lease_id,
                "owner": "existing-worker",
                "expires_at": datetime.now(UTC) + timedelta(seconds=60),
            }
        )
        yield db_name, lease_id
    finally:
        client.drop_database(db_name)
        client.close()


# ----------------------------------------------------------- help & surface


def test_command_is_listed_under_servers() -> None:
    out = CliRunner().invoke(cli, ["--help"]).output
    servers = out.split("Servers:")[1].split("\n\n")[0]
    assert "embedding-worker" in servers


def test_help_names_connection_database_and_worker_options() -> None:
    out = _run("--help").output
    for word in (
        "MODEL",
        "--connection-string",
        "--connection-string-env",
        "--connection-string-file",
        "--database",
        "--batch-size",
        "--max-wait",
        "--retries",
        "--lease-seconds",
        "BEANIE_DB",
    ):
        assert word in out
    assert "--uri" not in out


def test_old_module_entry_points_are_gone() -> None:
    for name in ("main", "_build_parser", "_connection_uri", "_load_model"):
        assert not hasattr(embedding_worker, name)
    assert not hasattr(embedding_worker, "argparse")
    assert callable(embedding_worker.run_embedding_worker)


# --------------------------------------------- connection & database resolution


def test_connection_string_option_connects_to_target_database() -> None:
    with _held_lease_database() as (db_name, lease_id):
        result = _run(
            INDEXED_MODEL,
            "--connection-string",
            _dsn_without_database(),
            "--database",
            db_name,
            *FAST,
        )
        _clean_failure(result, lease_id, "Stop the other worker")


def test_named_connection_string_env_var_is_used(
    monkeypatch: Any,
) -> None:
    with _held_lease_database() as (db_name, lease_id):
        monkeypatch.setenv("MY_URI", _dsn_without_database())
        result = _run(
            INDEXED_MODEL,
            "--connection-string-env",
            "MY_URI",
            "--database",
            db_name,
            *FAST,
        )
        _clean_failure(result, lease_id, "Stop the other worker")


def test_connection_string_file_is_used(tmp_path: Path) -> None:
    with _held_lease_database() as (db_name, lease_id):
        secret = tmp_path / "uri.txt"
        secret.write_text(f"{_dsn_without_database()}\n", encoding="utf-8")
        secret.chmod(0o600)
        result = _run(
            INDEXED_MODEL,
            "--connection-string-file",
            str(secret),
            "--database",
            db_name,
            *FAST,
        )
        _clean_failure(result, lease_id, "Stop the other worker")


def test_default_uri_and_database_env_vars_are_used(
    monkeypatch: Any,
) -> None:
    with _held_lease_database() as (db_name, lease_id):
        monkeypatch.setenv("BEANIE_URI", _dsn_without_database())
        monkeypatch.setenv("BEANIE_DB", db_name)
        result = _run(INDEXED_MODEL, *FAST)
        _clean_failure(result, lease_id, "Stop the other worker")


def test_database_option_overrides_database_env_var(
    monkeypatch: Any,
) -> None:
    with _held_lease_database() as (db_name, lease_id):
        monkeypatch.setenv("BEANIE_URI", _dsn_without_database())
        monkeypatch.setenv("BEANIE_DB", unique_database_name("other"))
        result = _run(INDEXED_MODEL, "--database", db_name, *FAST)
        _clean_failure(result, lease_id, "Stop the other worker")


def test_database_in_connection_string_is_used_when_flag_omitted() -> None:
    with _held_lease_database() as (db_name, lease_id):
        result = _run(
            INDEXED_MODEL,
            "--connection-string",
            dsn_with_database(db_name),
            *FAST,
        )
        _clean_failure(result, lease_id, "Stop the other worker")


# -------------------------------------------- error handling & option checks


def test_unset_named_env_var_stops_naming_the_variable() -> None:
    result = _run(
        INDEXED_MODEL,
        "--connection-string-env",
        "MY_URI",
        "--database",
        "shop",
    )
    _clean_failure(result, "MY_URI")


def test_missing_connection_string_stops_naming_beanie_uri() -> None:
    result = _run(INDEXED_MODEL, "--database", "shop")
    _clean_failure(result, "no connection string", "BEANIE_URI")


def test_empty_connection_string_file_stops_with_error(
    tmp_path: Path,
) -> None:
    empty = tmp_path / "empty.txt"
    empty.write_text("\n", encoding="utf-8")
    empty.chmod(0o600)
    result = _run(
        INDEXED_MODEL,
        "--connection-string-file",
        str(empty),
        "--database",
        "shop",
    )
    _clean_failure(result, "is empty")


def test_missing_database_stops_and_says_where_to_set_it() -> None:
    result = _run(
        INDEXED_MODEL,
        "--connection-string",
        _dsn_without_database(),
        *FAST,
    )
    _clean_failure(result, "no database", "database name")


@pytest.mark.parametrize(
    "model, words",
    [
        ("tests.odm.embedding.test_worker_cli", ["module:Class"]),
        ("no_such_module_here:Thing", ["no_such_module_here"]),
        ("tests.odm.embedding.test_worker_cli:Nope", ["Nope"]),
        ("beanie:init_beanie", ["is not a Beanie Document"]),
        (f"{__name__}:NotADocument", ["is not a Beanie Document"]),
    ],
)
def test_bad_model_stops_before_connection(
    model: str, words: list[str]
) -> None:
    result = _run(
        model,
        "--connection-string",
        _dsn_without_database(),
        "--database",
        "shop",
        *FAST,
    )
    _clean_failure(result, *words)


@pytest.mark.parametrize(
    "flag, value, name",
    [
        ("--batch-size", "0", "batch_size"),
        ("--batch-size", "-5", "batch_size"),
        ("--max-wait", "-1", "max_wait"),
        ("--max-wait", "nan", "max_wait"),
        ("--retries", "-1", "retries"),
        ("--lease-seconds", "0", "lease_seconds"),
        ("--lease-seconds", "-5", "lease_seconds"),
        ("--lease-seconds", "nan", "lease_seconds"),
        ("--lease-seconds", "99999999", "lease_seconds"),
    ],
)
def test_bad_option_value_stops_with_name_and_hint(
    flag: str, value: str, name: str
) -> None:
    result = _run(
        INDEXED_MODEL,
        "--connection-string",
        _dsn_without_database(),
        "--database",
        "shop",
        flag,
        value,
    )
    _clean_failure(result, name, "Leave ")


def test_model_error_precedes_missing_connection_string() -> None:
    result = _run("no_such_module_here:Thing")
    _clean_failure(result, "no_such_module_here")
    assert "no connection string" not in result.output


def test_option_error_precedes_missing_connection_string() -> None:
    result = _run(INDEXED_MODEL, "--batch-size", "0")
    _clean_failure(result, "batch_size", "Leave ")
    assert "no connection string" not in result.output


def test_model_without_embedding_index_fails_with_clean_message_and_hint() -> (
    None
):
    db_name = unique_database_name("cli")
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        result = _run(
            PLAIN_MODEL,
            "--connection-string",
            _dsn_without_database(),
            "--database",
            db_name,
            *FAST,
        )
        _clean_failure(result, "embedder", "Settings.search_indexes")
    finally:
        client.drop_database(db_name)
        client.close()


def test_retries_and_lease_seconds_options_reach_worker() -> None:
    with _held_lease_database() as (db_name, lease_id):
        result = _run(
            INDEXED_MODEL,
            "--connection-string",
            _dsn_without_database(),
            "--database",
            db_name,
            "--retries",
            "1",
            "--lease-seconds",
            "12",
            *FAST,
        )
        _clean_failure(
            result, lease_id, "within 12 seconds", "Stop the other worker"
        )


@pytest.mark.parametrize("retries_arg, expected_calls", [("0", 1), ("1", 2)])
def test_retries_option_controls_embedder_retry_count(
    retries_arg: str, expected_calls: int
) -> None:
    RETRYING_EMBEDDER.reset()
    db_name = unique_database_name("cli_retry")
    client: MongoClient[Any] = MongoClient(server_dsn())
    stop_event = threading.Event()
    inserted = threading.Event()

    def _insert_after_watch_opens() -> None:
        deadline = time.monotonic() + 10.0
        while not stop_event.is_set() and time.monotonic() < deadline:
            if (
                client[db_name][TOKEN_COLLECTION].find_one(
                    {"_id": RetryingCliArticle.__name__}
                )
                is not None
            ):
                client[db_name][RetryingCliArticle.__name__].insert_one(
                    {"description": "trigger retry"}
                )
                inserted.set()
                return
            time.sleep(0.05)

    feeder = threading.Thread(target=_insert_after_watch_opens, daemon=True)
    feeder.start()
    try:
        result = _run(
            RETRYING_MODEL,
            "--connection-string",
            _dsn_without_database(),
            "--database",
            db_name,
            "--batch-size",
            "1",
            "--max-wait",
            "0",
            "--retries",
            retries_arg,
            *FAST,
        )
    finally:
        stop_event.set()
        feeder.join(timeout=5.0)
        client.drop_database(db_name)
        client.close()

    assert result.exit_code != 0, result.output
    assert inserted.is_set(), (
        f"worker never opened change stream: {result.output}"
    )
    assert RETRYING_EMBEDDER.calls == expected_calls
