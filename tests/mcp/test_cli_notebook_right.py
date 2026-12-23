"""Feature tests for granting and revoking the direct notebook right via CLI."""

from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")

SERVICE_COLLECTION = "_beanie_admin"
NOTEBOOK_DIRECT_RIGHT = "$tools:notebook-direct"
NOTEBOOK_DIRECT_WARNING = (
    "A person with this right can open a notebook that connects to the "
    "database with the notebook login of this server. In it they can read "
    "ALL the collections that login can read, including sensitive fields, "
    "other people's rows and rows that are marked as deleted. The notebook "
    "IGNORES this role's collection list, deny list and the limits of the "
    "panel. Reads are not logged one by one: only the start, the stop and "
    "every run (a hash of the code) are. The only boundary is the rights of "
    "the MongoDB login. The local kind runs on this machine with no "
    "isolation (the code can reach whatever the machine can reach); only "
    "the container kind is isolated. Hiding of sensitive fields in Beanie "
    "only prevents accidents (a value printed, logged or saved by chance); "
    "it does not stop anyone who reads the data on purpose. Give this right "
    "only to people who may see everything in this database."
)


def _run(sync_database: Database[Any], *args: str) -> Any:
    return CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            *args,
        ],
    )


def _journal_entries(
    sync_database: Database[Any], action: str
) -> list[dict[str, Any]]:
    return list(
        sync_database[journal_collection(SERVICE_COLLECTION)].find(
            {"security": True, "action": action}
        )
    )


def test_role_created_with_flag_holds_right_and_prints_warning(
    sync_database: Database[Any],
) -> None:
    made = _run(
        sync_database,
        "role",
        "create",
        "direct",
        "--mode",
        "full",
        "--right",
        NOTEBOOK_DIRECT_RIGHT,
        "--notebook-login",
        "analysts",
    )
    assert made.exit_code == 0, made.output
    assert "Notebook with direct database access" in made.output
    assert (
        "Give this right only to people who may read every row and field of the collections that login reaches."
        in " ".join(made.output.split())
    )
    listing = _run(sync_database, "role", "list")
    line = next(x for x in listing.output.splitlines() if "direct" in x)
    assert "notebook" in line.lower()


def test_grant_is_recorded_in_journal_with_right_and_role(
    sync_database: Database[Any],
) -> None:
    _run(
        sync_database,
        "role",
        "create",
        "direct",
        "--mode",
        "full",
        "--right",
        NOTEBOOK_DIRECT_RIGHT,
        "--notebook-login",
        "analysts",
    )
    [entry] = _journal_entries(sync_database, "grant")
    assert entry["status"] == "done"
    assert entry["detail"]["right"] == NOTEBOOK_DIRECT_RIGHT
    assert entry["detail"]["target"] == "direct"
    assert entry["detail"]["kind"] == "role"
    assert NOTEBOOK_DIRECT_WARNING not in repr(entry)


def test_role_without_flag_does_not_hold_right_and_logs_nothing(
    sync_database: Database[Any],
) -> None:
    _run(
        sync_database,
        "role",
        "create",
        "plain",
        "--mode",
        "full",
        "--right",
        "$admin:users",
    )
    listing = _run(sync_database, "role", "list")
    line = next(x for x in listing.output.splitlines() if "plain" in x)
    assert "direct notebook" not in line
    assert _journal_entries(sync_database, "grant") == []


def test_saving_role_again_without_flag_revokes_the_right(
    sync_database: Database[Any],
) -> None:
    _run(
        sync_database,
        "role",
        "create",
        "direct",
        "--mode",
        "full",
        "--right",
        NOTEBOOK_DIRECT_RIGHT,
        "--notebook-login",
        "analysts",
    )
    again = _run(
        sync_database,
        "role",
        "create",
        "direct",
        "--mode",
        "full",
        "--replace",
    )
    assert again.exit_code == 0, again.output
    [entry] = _journal_entries(sync_database, "revoke")
    assert entry["detail"]["target"] == "direct"
    listing = _run(sync_database, "role", "list")
    line = next(
        x for x in listing.output.splitlines() if x.split()[:1] == ["direct"]
    )
    assert "direct notebook" not in line
