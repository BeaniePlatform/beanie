"""People, roles and tokens by the command line and by the panel: one rule, one log."""

from __future__ import annotations

import asyncio
import html
import re
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._rights import Group, every_right
from beanie.auth import ADMINISTRATOR
from beanie.executors.cli import cli
from beanie.fields import Sensitive
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import (
    FULL_SET_IS_ADMIN,
    SERVICE_COLLECTION,
    Accounts,
)
from beanie.platform.access._journal import journal_collection
from beanie.platform.access._sensitive_warning import WARNING_TEXT
from beanie.platform.admin import AdminConfig
from tests.support.admin import SERVER_SECRET, open_admin_client
from tests.support.admin_flow import another_browser, sign_in
from tests.support.database import init_on, scratch_database, server_dsn

pytestmark = [pytest.mark.scenario, pytest.mark.e2e]

PASSWORD = "a long password"
THIS_MODULE = "tests.admin.test_scenario_account_commands"
OPERATOR = "command line"
LAST_ADMIN = "this is the last administrator"
NOT_STORED = {
    "_id",
    "user_id",
    "created_at",
    "last_login",
    "last_used",
    "used_at",
    "updated_at",
    "secret_hash",
    "hint",
    "password_hash",
    "absolute_at",
    "expires_at",
    "user_agent",
    "address",
}
READER_FORM = {
    "name": "reader",
    "mode": "read-only",
    "collections": "selected",
    "select_names": "customers",
    "all": ["READ", "QUERY", "EXPORT", "HISTORY"],
    "assistant": "on",
}


class Customer(Document):
    name: str
    email: Sensitive[str]

    class Settings:
        name = "customers"


def _words(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(page)))


async def _cli(database: str, *args: str, input: str | None = None) -> Any:
    runner = CliRunner()
    return await asyncio.to_thread(
        runner.invoke,
        cli,
        [
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            database,
            *args,
        ],
        input=input,
    )


async def _stored(db: AsyncDatabase[Any]) -> dict[str, list[dict[str, Any]]]:
    """The roles, people and API tokens of a database, without what differs by nature."""
    found: dict[str, list[dict[str, Any]]] = {}
    for suffix in ("roles", "users", "tokens"):
        rows = [
            {k: v for k, v in row.items() if k not in NOT_STORED}
            async for row in db[f"{SERVICE_COLLECTION}_{suffix}"].find({})
        ]
        if suffix == "tokens":
            rows = [r for r in rows if r.get("kind") == "api"]
        found[suffix] = sorted(rows, key=lambda row: str(row.get("name")))
    return found


async def _role_names(db: AsyncDatabase[Any]) -> list[str]:
    return sorted(
        [
            row["name"]
            async for row in db[f"{SERVICE_COLLECTION}_roles"].find({})
        ]
    )


async def _security(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [
        row
        async for row in db[journal_collection(SERVICE_COLLECTION)]
        .find({"security": True})
        .sort("at", 1)
    ]


async def test_adm_78_the_command_line_and_the_panel_change_people_by_one_rule_and_log_alike() -> (
    None
):
    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
        history=True,
        notebook_logins={"any": False},
    )
    async with (
        scratch_database("scenario_people_panel") as by_panel,
        scratch_database("scenario_people_cli") as by_cli,
    ):
        for db in (by_panel, by_cli):
            await init_on(db, Customer, skip_indexes=True)
            accounts = Accounts(db)
            await accounts._start(indexes=True)
            await accounts.create_user(
                "root", [ADMINISTRATOR.name], password=PASSWORD
            )
        async with open_admin_client(
            by_panel, config=config, signed_in=False, models=[Customer]
        ) as root:
            await sign_in(root, "root", PASSWORD, SERVER_SECRET)

            # a role on a collection with a Sensitive field: the same warning
            previewed = await root.post(
                "/admin/roles/preview", data=READER_FORM
            )
            said = WARNING_TEXT.format(collection="customers", fields="email")
            assert said in _words(previewed.text)
            made = await _cli(
                by_cli.name,
                "role",
                "create",
                "reader",
                "--mode",
                "read-only",
                "--collections",
                "selected",
                "--select-name",
                "customers",
                "--models",
                THIS_MODULE,
            )
            assert made.exit_code == 0, made.output
            assert f"Warning: {said}" in made.output
            assert (
                await root.post("/admin/roles/add", data=READER_FORM)
            ).status_code == 303

            # the full set of rights is the administrator's: refused with one text
            every = every_right()
            full_form = {
                "name": "everything",
                "mode": "full",
                "collections": "all",
                "all": [r.name for r in every if r.group is Group.DATA],
                "assistant": "on",
                "notebook": "on",
                "notebook_login": "any",
                "extra": [r.name for r in every if r.group is Group.ADMIN],
            }
            refused_by_panel = await root.post(
                "/admin/roles/add", data=full_form
            )
            full_args = [
                "role",
                "create",
                "everything",
                "--mode",
                "full",
                "--collections",
                "all",
                "--notebook-login",
                "any",
            ]
            for right in every:
                full_args += ["--right", right.value]
            refused_by_cli = await _cli(by_cli.name, *full_args)
            hint = "Give this role at least one right fewer, or use the built-in admin role."
            assert refused_by_panel.status_code == 400
            assert FULL_SET_IS_ADMIN in _words(refused_by_panel.text)
            assert hint in _words(refused_by_panel.text)
            assert refused_by_cli.exit_code == 1
            assert FULL_SET_IS_ADMIN in refused_by_cli.output
            assert hint in refused_by_cli.output

            # a person with the role, and a token of the person
            added = await root.post(
                "/admin/users/add",
                data={"name": "ann", "role": "reader", "password": PASSWORD},
            )
            assert added.status_code == 303
            created = await _cli(
                by_cli.name,
                "user",
                "create",
                "ann",
                "--role",
                "reader",
                "--password",
                input=f"{PASSWORD}\n{PASSWORD}\n",
            )
            assert created.exit_code == 0, created.output
            ann = another_browser(root)
            try:
                await sign_in(ann, "ann", PASSWORD, SERVER_SECRET)
                token = await ann.post(
                    "/account/tokens",
                    data={
                        "name": "small",
                        "way": "rights",
                        "right": ["read"],
                        "expires": "never",
                    },
                )
                assert token.status_code == 200
            finally:
                await ann.aclose()
            made_token = await _cli(
                by_cli.name,
                "token",
                "create",
                "ann",
                "--name",
                "small",
                "--scope",
                "read-only",
                "--scope",
                "read",
            )
            assert made_token.exit_code == 0, made_token.output

            # the last administrator stays, with the same words
            demoted_by_panel = await root.post(
                "/admin/users/role", data={"name": "root", "role": "reader"}
            )
            demoted_by_cli = await _cli(
                by_cli.name, "user", "role", "root", "reader"
            )
            assert demoted_by_panel.status_code == 400
            assert LAST_ADMIN in _words(demoted_by_panel.text)
            assert demoted_by_cli.exit_code == 1
            assert LAST_ADMIN in demoted_by_cli.output
            assert "Make another user an administrator first." in _words(
                demoted_by_panel.text
            )
            assert (
                "Make another user an administrator first."
                in demoted_by_cli.output
            )

            # the one result: the same roles, people and tokens in both databases
            stored_by_panel = await _stored(by_panel)
            stored_by_cli = await _stored(by_cli)
            assert stored_by_panel == stored_by_cli
            assert [r["name"] for r in stored_by_cli["roles"]] == ["reader"]
            assert [u["name"] for u in stored_by_cli["users"]] == [
                "ann",
                "root",
            ]
            assert stored_by_cli["tokens"][0]["limit"] == {
                "scope": "read-only read"
            }

        # the security log: the same entries, who asked told apart
        rows_by_panel = await _security(by_panel)
        rows_by_cli = await _security(by_cli)

        def shape(row: dict[str, Any]) -> tuple[Any, ...]:
            detail = {k: v for k, v in row["detail"].items() if k != "by"}
            return (row["action"], detail, row["status"], row["error"])

        # every change that was made is in both logs, word for word
        assert [shape(r) for r in rows_by_panel if r["status"] == "done"] == [
            shape(r) for r in rows_by_cli if r["status"] == "done"
        ]
        assert [r["action"] for r in rows_by_cli if r["status"] == "done"] == [
            "role_rights",
            "role_collections",
            "user_add",
            "token_create",
        ]
        # a refused demotion of the last administrator is in both, as failed:
        # one row for the action that was asked, none for its side effects
        for rows in (rows_by_panel, rows_by_cli):
            assert [
                r["action"]
                for r in rows
                if r["status"] == "failed" and r["detail"]["target"] == "root"
            ] == ["user_roles"]
            (refused_row,) = [
                r
                for r in rows
                if r["action"] == "user_roles" and r["status"] == "failed"
            ]
            assert shape(refused_row) == (
                "user_roles",
                {"target": "root", "before": ["admin"], "after": ["reader"]},
                "failed",
                f"{LAST_ADMIN}. Make another user an administrator first.",
            )
        assert {r["user"] for r in rows_by_cli} == {None}
        assert {r["detail"]["by"] for r in rows_by_cli} == {OPERATOR}
        people = {
            str(row["_id"])
            async for row in by_panel[f"{SERVICE_COLLECTION}_users"].find({})
        }
        assert {r["user"] for r in rows_by_panel} <= people
        assert all("by" not in r["detail"] for r in rows_by_panel)

        # the page of the log shows the entries of the command line as such
        async with open_admin_client(
            by_cli, config=config, signed_in=False, models=[Customer]
        ) as again:
            await sign_in(again, "root", PASSWORD, SERVER_SECRET)
            page = _words((await again.get("/admin/security")).text)
        assert page.count(OPERATOR) >= len(rows_by_cli)
        for action in ("user_add", "user_roles", "role_rights"):
            assert action in page


async def test_adm_78_with_the_history_off_the_panel_changes_no_account_and_the_command_line_still_logs() -> (
    None
):
    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
        history=False,
    )
    async with scratch_database("scenario_people_nohistory") as db:
        await init_on(db, Customer, skip_indexes=True)
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        await accounts.create_user(
            "root", [ADMINISTRATOR.name], password=PASSWORD
        )
        async with open_admin_client(
            db, config=config, signed_in=False, models=[Customer]
        ) as root:
            await sign_in(root, "root", PASSWORD, SERVER_SECRET)
            refused = await root.post("/admin/roles/add", data=READER_FORM)
            assert refused.status_code == 400
            assert "Turn the history on" in _words(refused.text)
        assert await _security(db) == []
        assert await _role_names(db) == []

        made = await _cli(
            db.name,
            "--no-history",
            "role",
            "create",
            "reader",
            "--mode",
            "read-only",
            "--collections",
            "all",
        )
        assert made.exit_code == 0, made.output
        assert await _role_names(db) == ["reader"]
        rows = await _security(db)
        assert {r["action"] for r in rows} == {
            "role_rights",
            "role_collections",
        }
        assert {r["detail"]["by"] for r in rows} == {OPERATOR}
        assert {r["status"] for r in rows} == {"done"}
