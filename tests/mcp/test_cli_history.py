"""Feature tests for `history retain` on `beanie mcp` and `beanie admin`."""

import datetime as dt
import os
import pty
import select
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

import beanie.platform.admin as admin_pkg
import beanie.platform.mcp as mcp_pkg
from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")

SERVICE_COLLECTION = "_beanie_admin"
OWN_TTL_CONFIG = """
[collections.orders]
history_ttl = "P7D"
"""


def _run(
    sync_database: Database[Any],
    product: str,
    *args: str,
    config: Path | None = None,
    input: str | None = None,
) -> Any:
    prefix = [product]
    if config is not None:
        prefix.extend(["--config", str(config)])
    return CliRunner().invoke(
        cli,
        [
            *prefix,
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "history",
            "retain",
            *args,
        ],
        input=input,
    )


def _seed(
    sync_database: Database[Any],
    days_ago: int,
    collection: str | None = None,
) -> None:
    at = dt.datetime.now(dt.UTC) - dt.timedelta(days=days_ago)
    doc: dict[str, Any] = {"security": False, "action": "edit", "at": at}
    if collection is not None:
        doc["collection"] = collection
    sync_database[journal_collection(SERVICE_COLLECTION)].insert_one(doc)


def _stamped_count(
    sync_database: Database[Any], collection: str | None = None
) -> int:
    query: dict[str, Any] = {"expires_at": {"$ne": None}}
    if collection is not None:
        query["security"] = False
        query["collection"] = collection
    return sync_database[
        journal_collection(SERVICE_COLLECTION)
    ].count_documents(query)


def _stamped_by_the_run(sync_database: Database[Any]) -> int:
    """What the run reports it stamped: the run makes the expiry index, so
    an entry past its span may be deleted by the server a moment later."""
    row = sync_database[journal_collection(SERVICE_COLLECTION)].find_one(
        {"action": "history_retain"}
    )
    assert row is not None
    return int(row["affected"])


def _run_in_pty(
    sync_database: Database[Any], product: str, typed: bytes, *args: str
) -> tuple[int, str]:
    master_fd, slave_fd = pty.openpty()
    chunks: list[bytes] = []
    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from beanie.executors.cli import cli; cli()",
                product,
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "history",
                "retain",
                *args,
            ],
            cwd=REPOSITORY,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
        )
        os.close(slave_fd)
        slave_fd = -1
        os.write(master_fd, typed)
        while True:
            ready, _, _ = select.select([master_fd], [], [], 0.2)
            if ready:
                try:
                    data = os.read(master_fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                chunks.append(data)
            elif proc.poll() is not None:
                break
        exit_code = proc.wait(timeout=30)
        return exit_code, b"".join(chunks).decode("utf-8", errors="replace")
    finally:
        if slave_fd != -1:
            os.close(slave_fd)
        os.close(master_fd)


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_both_products_have_history_retain_dry_run(
    sync_database: Database[Any], product: str
) -> None:
    _seed(sync_database, 1)
    result = _run(sync_database, product, "--ttl", "90d", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "would be stamped: 1" in result.output
    assert "dry run" in result.output
    assert _stamped_count(sync_database) == 0


def test_bad_ttl_value_is_refused_with_hint(
    sync_database: Database[Any],
) -> None:
    result = _run(sync_database, "admin", "--ttl", "1y")
    assert result.exit_code != 0
    assert "P365D" in result.output


def test_without_terminal_and_without_yes_deleting_is_refused(
    sync_database: Database[Any],
) -> None:
    _seed(sync_database, 400)
    result = _run(sync_database, "admin", "--ttl", "90d")
    assert result.exit_code != 0
    assert "1 entries" in result.output
    assert _stamped_count(sync_database) == 0


def test_yes_flag_stamps_entries_past_ttl(
    sync_database: Database[Any],
) -> None:
    _seed(sync_database, 400)
    result = _run(sync_database, "mcp", "--ttl", "90d", "--yes")
    assert result.exit_code == 0, result.output
    assert "would be deleted now: 1" in result.output
    assert _stamped_by_the_run(sync_database) == 1


def test_typed_number_on_real_pty_confirms_retain(
    sync_database: Database[Any],
) -> None:
    _seed(sync_database, 400)
    exit_code, output = _run_in_pty(
        sync_database, "admin", b"1\n", "--ttl", "90d"
    )
    assert exit_code == 0, output
    assert "would be deleted now: 1" in output
    assert "Traceback" not in output
    assert _stamped_by_the_run(sync_database) == 1


def test_wrong_number_on_real_pty_refuses_retain(
    sync_database: Database[Any],
) -> None:
    _seed(sync_database, 400)
    exit_code, output = _run_in_pty(
        sync_database, "admin", b"7\n", "--ttl", "90d"
    )
    assert exit_code != 0
    assert "1 entries" in output
    assert "Nothing was changed." in output
    assert "Traceback" not in output
    assert _stamped_count(sync_database) == 0


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_collection_with_own_history_ttl_is_left_alone(
    sync_database: Database[Any], tmp_path: Path, product: str
) -> None:
    config = tmp_path / "beanie.toml"
    config.write_text(OWN_TTL_CONFIG, encoding="utf-8")
    _seed(sync_database, 1, collection="orders")
    _seed(sync_database, 1, collection="invoices")
    result = _run(
        sync_database, product, "--ttl", "90d", "--yes", config=config
    )
    assert result.exit_code == 0, result.output
    assert _stamped_count(sync_database, "invoices") == 1
    assert _stamped_count(sync_database, "orders") == 0
    assert "skipped (own value): 1" in result.output
    assert "collections: orders" in result.output


def test_named_collection_gets_ttl_even_with_own_config(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    config = tmp_path / "beanie.toml"
    config.write_text(OWN_TTL_CONFIG, encoding="utf-8")
    _seed(sync_database, 1, collection="orders")
    _seed(sync_database, 1, collection="invoices")
    result = _run(
        sync_database,
        "admin",
        "--ttl",
        "90d",
        "--collection",
        "orders",
        "--yes",
        config=config,
    )
    assert result.exit_code == 0, result.output
    assert _stamped_count(sync_database, "orders") == 1
    assert _stamped_count(sync_database, "invoices") == 0


def test_retain_is_not_reachable_from_admin_or_mcp_packages() -> None:
    for package in (admin_pkg, mcp_pkg):
        assert package.__file__ is not None
        for path in Path(package.__file__).parent.rglob("*.py"):
            assert "_retain" not in path.read_text(encoding="utf-8"), path
