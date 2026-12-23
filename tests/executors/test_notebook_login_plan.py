"""Feature tests for `beanie notebook login-plan` reading stored AccessRole(s) read-only."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import AsyncMongoClient, MongoClient

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.executors._notebook_login import notebook_group
from beanie.fields import Sensitive
from beanie.platform.access._accounts import Accounts, protected_collections
from beanie.platform.access._role import AccessRole, Collections
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature


class CatalogOrder(Document):
    sku: str
    total: int


class CustomerRecord(Document):
    handle: str
    email: Sensitive[str]


@pytest.fixture
def plan_db() -> Iterator[tuple[str, str]]:
    dsn = server_dsn()
    name = unique_database_name("nb_plan")
    client: MongoClient[Any] = MongoClient(dsn)
    client.drop_database(name)
    try:
        yield dsn, name
    finally:
        client.drop_database(name)
        client.close()


def _seed_roles(dsn: str, db_name: str, *roles: AccessRole) -> None:
    async def run() -> None:
        client: AsyncMongoClient[Any] = AsyncMongoClient(dsn)
        try:
            accounts = Accounts(client[db_name])
            await accounts._start(indexes=True)
            for role in roles:
                await accounts.create_role(role)
        finally:
            await client.close()

    asyncio.run(run())


def _seed_collections(dsn: str, db_name: str, *names: str) -> None:
    client: MongoClient[Any] = MongoClient(dsn)
    try:
        db = client[db_name]
        for coll in names:
            db[coll].insert_one({"kind": coll})
    finally:
        client.close()


def _invoke(dsn: str, db_name: str, *args: str) -> Any:
    return CliRunner().invoke(
        notebook_group,
        [
            "login-plan",
            "--connection-string",
            dsn,
            "--database",
            db_name,
            *args,
        ],
    )


def _allowed_from_json(output: str) -> tuple[str, list[str]]:
    steps = json.loads(output)
    create_role = next(
        s["command"] for s in steps if "createRole" in s["command"]
    )
    collections = [
        p["resource"]["collection"]
        for p in create_role["privileges"]
        if p["resource"]["collection"]
    ]
    return str(create_role["createRole"]), collections


def test_login_plan_cli_single_role_all_json_and_mongosh(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(dsn, db_name, "orders", "products")
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="analysts_all",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="analysts",
        ),
    )

    as_json = _invoke(
        dsn, db_name, "--role", "analysts_all", "--format", "json"
    )
    assert as_json.exit_code == 0, as_json.output
    role_name, collections = _allowed_from_json(as_json.output)
    assert role_name == "beanie_notebook_analysts"
    assert collections == ["orders", "products"]
    for protected in protected_collections():
        assert protected not in collections

    as_mongosh = _invoke(dsn, db_name, "--role", "analysts_all", "--replace")
    assert as_mongosh.exit_code == 0, as_mongosh.output
    assert "beanie_notebook_analysts" in as_mongosh.output
    assert "passwordPrompt()" in as_mongosh.output
    assert "dropUser" in as_mongosh.output
    assert "dropRole" in as_mongosh.output


def test_login_plan_cli_single_role_non_sensitive_with_models(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(
        dsn, db_name, "CatalogOrder", "CustomerRecord", "unmodeled_raw"
    )
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="safe_readers",
            mode=Mode.READ_ONLY,
            collections=Collections.NON_SENSITIVE,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="safe",
        ),
    )

    result = _invoke(
        dsn,
        db_name,
        "--role",
        "safe_readers",
        "--models",
        __name__,
        "--format",
        "json",
    )
    assert result.exit_code == 0, result.output
    role_name, collections = _allowed_from_json(result.output)
    assert role_name == "beanie_notebook_safe"
    assert collections == ["CatalogOrder"]


def test_login_plan_cli_non_sensitive_without_models_refuses_with_hint(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(dsn, db_name, "CatalogOrder", "CustomerRecord")
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="safe_readers",
            mode=Mode.READ_ONLY,
            collections=Collections.NON_SENSITIVE,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="safe",
        ),
    )

    result = _invoke(dsn, db_name, "--role", "safe_readers")
    assert result.exit_code != 0
    assert "collection" in result.output.lower()
    assert "--models" in result.output


def test_login_plan_cli_single_role_selected_with_exclude(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(
        dsn, db_name, "orders", "sales_q1", "sales_private", "other"
    )
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="sales_nb",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("orders"), Prefix("sales_")),
            exclude=(Name("sales_private"),),
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="sales",
        ),
    )

    result = _invoke(dsn, db_name, "--role", "sales_nb", "--format", "json")
    assert result.exit_code == 0, result.output
    role_name, collections = _allowed_from_json(result.output)
    assert role_name == "beanie_notebook_sales"
    assert collections == ["orders", "sales_q1"]


def test_login_plan_cli_multi_role_merge_shared_notebook_login(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(
        dsn, db_name, "orders", "products", "shared", "secret", "other"
    )
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="orders_nb",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("orders"), Name("shared")),
            exclude=(Name("secret"),),
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="team",
        ),
        AccessRole(
            name="products_nb",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("products"), Name("secret")),
            exclude=(Name("shared"),),
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="team",
        ),
    )

    result = _invoke(
        dsn,
        db_name,
        "--role",
        "orders_nb",
        "--role",
        "products_nb",
        "--format",
        "json",
    )
    assert result.exit_code == 0, result.output
    role_name, collections = _allowed_from_json(result.output)
    assert role_name == "beanie_notebook_team"
    assert collections == ["orders", "products"]


def test_login_plan_cli_refuses_differing_notebook_logins_with_hint(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(dsn, db_name, "orders")
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="role_a",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="analysts",
        ),
        AccessRole(
            name="role_b",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="finance",
        ),
    )

    result = _invoke(dsn, db_name, "--role", "role_a", "--role", "role_b")
    assert result.exit_code != 0
    assert "analysts" in result.output
    assert "finance" in result.output
    assert "notebook_login" in result.output


def test_login_plan_cli_refuses_missing_role_with_hint(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(dsn, db_name, "orders")
    result = _invoke(dsn, db_name, "--role", "nonexistent")
    assert result.exit_code != 0
    assert "nonexistent" in result.output
    assert "no role" in result.output.lower()
    assert "Roles:" in result.output


def test_login_plan_cli_refuses_role_without_notebook_right_with_hint(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(dsn, db_name, "orders")
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="plain_reader",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ},
        ),
    )

    result = _invoke(dsn, db_name, "--role", "plain_reader")
    assert result.exit_code != 0
    assert "plain_reader" in result.output
    assert "notebook" in result.output.lower()
    assert "--notebook-login" in result.output


@pytest.mark.parametrize(
    "legacy_args",
    [
        ("--roles", "analysts"),
        ("--non-sensitive",),
        ("--collection", "orders"),
    ],
)
def test_login_plan_cli_refuses_removed_legacy_flags(
    plan_db: tuple[str, str], legacy_args: tuple[str, ...]
) -> None:
    _, db_name = plan_db
    result = CliRunner().invoke(
        notebook_group, ["login-plan", "--database", db_name, *legacy_args]
    )
    assert result.exit_code != 0
    assert "no such option" in result.output.lower()
    assert legacy_args[0] in result.output


def test_login_plan_cli_is_read_only_and_writes_nothing_to_mongodb(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(dsn, db_name, "orders")
    client: MongoClient[Any] = MongoClient(dsn)
    try:
        db = client[db_name]
        # Before Accounts has ever been initialized, login-plan must not create
        # any _beanie_admin_* collections or indexes.
        missing = _invoke(dsn, db_name, "--role", "missing")
        assert missing.exit_code != 0
        assert "missing" in missing.output
        assert "no role" in missing.output.lower()
        assert sorted(db.list_collection_names()) == ["orders"]

        # With a stored role present, running login-plan must leave collections,
        # document counts, and indexes untouched.
        _seed_roles(
            dsn,
            db_name,
            AccessRole(
                name="analysts",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights={Right.READ, Right.NOTEBOOK},
                notebook_login="analysts",
            ),
        )
        before_names = sorted(db.list_collection_names())
        before_counts = {c: db[c].count_documents({}) for c in before_names}
        before_indexes = {
            c: sorted(db[c].index_information().keys()) for c in before_names
        }

        ok = _invoke(dsn, db_name, "--role", "analysts", "--format", "json")
        assert ok.exit_code == 0, ok.output

        after_names = sorted(db.list_collection_names())
        after_counts = {c: db[c].count_documents({}) for c in after_names}
        after_indexes = {
            c: sorted(db[c].index_information().keys()) for c in after_names
        }
        assert after_names == before_names
        assert after_counts == before_counts
        assert after_indexes == before_indexes
    finally:
        client.close()


def test_login_plan_cli_excludes_service_prefix_and_internal_collections(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(
        dsn,
        db_name,
        "orders",
        "_beanie_admin",
        "_beanie_admin_approvals",
        "_beanie_login_throttle",
        "_beanie_embedding_worker",
    )
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="analysts_all",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="analysts",
        ),
    )

    result = _invoke(
        dsn,
        db_name,
        "--role",
        "analysts_all",
        "--format",
        "json",
    )
    assert result.exit_code == 0, result.output
    _, collections = _allowed_from_json(result.output)
    assert collections == ["orders"]


def test_login_plan_cli_refuses_notebook_role_without_read_right(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(dsn, db_name, "orders")
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="nb_no_read",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.NOTEBOOK},
            notebook_login="analysts",
        ),
    )

    result = _invoke(dsn, db_name, "--role", "nb_no_read", "--format", "json")
    assert result.exit_code != 0
    assert "collection" in result.output.lower()
    assert (
        "check the role's collections and exclusions" in result.output.lower()
    )


def test_login_plan_cli_excludes_repeatable_names_and_prefixes(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(
        dsn,
        db_name,
        "orders",
        "products",
        "secret_one",
        "secret_two",
        "audit_log",
        "audit_events",
        "temp_cache",
    )
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="analysts_all",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="analysts",
        ),
    )

    result = _invoke(
        dsn,
        db_name,
        "--role",
        "analysts_all",
        "--exclude-name",
        "secret_one",
        "--exclude-name",
        "secret_two",
        "--exclude-prefix",
        "audit_",
        "--exclude-prefix",
        "temp_",
        "--format",
        "json",
    )
    assert result.exit_code == 0, result.output
    role_name, collections = _allowed_from_json(result.output)
    assert role_name == "beanie_notebook_analysts"
    assert collections == ["orders", "products"]


def test_login_plan_cli_exclude_refuses_empty_name_and_prefix(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    empty_name = _invoke(
        dsn, db_name, "--role", "analysts_all", "--exclude-name", ""
    )
    assert empty_name.exit_code == 2
    assert "a collection name is not empty" in empty_name.output

    empty_prefix = _invoke(
        dsn, db_name, "--role", "analysts_all", "--exclude-prefix", ""
    )
    assert empty_prefix.exit_code == 2
    assert "a prefix is not empty" in empty_prefix.output


def test_login_plan_cli_exclude_leaving_no_collections_refuses_with_hint(
    plan_db: tuple[str, str],
) -> None:
    dsn, db_name = plan_db
    _seed_collections(dsn, db_name, "orders", "audit_log")
    _seed_roles(
        dsn,
        db_name,
        AccessRole(
            name="analysts_all",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="analysts",
        ),
    )

    result = _invoke(
        dsn,
        db_name,
        "--role",
        "analysts_all",
        "--exclude-name",
        "orders",
        "--exclude-prefix",
        "audit_",
    )
    assert result.exit_code == 1
    assert "no collection is left" in result.output.lower()
    assert (
        "check the role's collections and exclusions" in result.output.lower()
    )
