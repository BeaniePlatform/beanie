"""Edit, delete and restore on the panel and in the tools of MCP: one rule for hooks, validation and the edit log."""

from __future__ import annotations

import html
import json
import re
from typing import Any

import pytest
from pydantic import Field

from beanie import Document
from beanie._modes import Mode
from beanie.actions import Delete, Restore, SaveChanges, before_event
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig
from beanie.platform.mcp import McpConfig
from tests.support.admin import SERVER_SECRET, open_admin_client
from tests.support.admin_flow import (
    edit_inline,
    editable_fields,
    inline_edit,
    sign_in,
    token_of,
)
from tests.support.database import init_on, scratch_database
from tests.support.mcp import connected, serving

pytestmark = [pytest.mark.scenario, pytest.mark.e2e]

PASSWORD = "a long password"
RAN: list[str] = []
"""The hooks that ran, in order."""


class Loud(Document):
    title: str = ""
    qty: int = Field(default=0, ge=0)

    class Settings:
        name = "loud_books"
        use_state_management = True
        use_revision = True
        use_soft_delete = True

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("loud change")

    @before_event(Delete)
    def on_delete(self) -> None:
        RAN.append("loud delete")

    @before_event(Restore)
    def on_restore(self) -> None:
        RAN.append("loud restore")


class Quiet(Document):
    title: str = ""
    qty: int = Field(default=0, ge=0)

    class Settings:
        name = "quiet_books"
        use_state_management = True
        use_revision = True
        use_soft_delete = True

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("quiet change")

    @before_event(Delete)
    def on_delete(self) -> None:
        RAN.append("quiet delete")

    @before_event(Restore)
    def on_restore(self) -> None:
        RAN.append("quiet restore")


RULES = {"loud_books": CollectionRules(run_hooks=True)}


async def _tool(session: Any, tool: str, arguments: dict[str, Any]) -> Any:
    result = await session.call_tool(tool, arguments)
    return json.loads(result.content[0].text)


def _change(collection: str, ident: Any, **values: Any) -> dict[str, Any]:
    return {
        "way": "object",
        "step": "change",
        "collection": collection,
        "filter": {"_id": str(ident)},
        "set": values,
    }


def _step(way: str, step: str, collection: str, ident: Any) -> dict[str, Any]:
    return {
        "way": way,
        "step": step,
        "collection": collection,
        "filter": {"_id": str(ident)},
    }


def _words(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(page)))


async def _stored(db: Any, collection: str, ident: Any) -> dict[str, Any]:
    row: dict[str, Any] | None = await db[collection].find_one({"_id": ident})
    assert row is not None
    return row


async def test_adm_74_the_panel_and_the_tools_edit_delete_and_restore_by_one_rule() -> (
    None
):
    panel_config = AdminConfig(
        run=RunMode.SERVER,
        mode=Mode.FULL,
        secret=SERVER_SECRET,
        secure_cookies=False,
        history=True,
        collections=RULES,
    )
    mcp_config = McpConfig(
        mode=Mode.FULL, run=RunMode.SERVER, history=True, collections=RULES
    )
    async with scratch_database("scenario_write_parity") as db:
        await init_on(db, Loud, Quiet, skip_indexes=True)
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        await accounts.create_user(
            "root", [ADMINISTRATOR.name], password=PASSWORD
        )
        kept = {
            "loud_books": (
                await Loud(title="p").insert(),
                await Loud(title="t").insert(),
            ),
            "quiet_books": (
                await Quiet(title="p").insert(),
                await Quiet(title="t").insert(),
            ),
        }
        RAN.clear()
        async with (
            open_admin_client(
                db,
                config=panel_config,
                signed_in=False,
                models=[Loud, Quiet],
            ) as panel,
            serving(db, mcp_config, MemoryAudit(), models=[Loud, Quiet]) as (
                url,
                mcp_accounts,
            ),
        ):
            await sign_in(panel, "root", PASSWORD, SERVER_SECRET)
            secret, _ = await mcp_accounts.create_token("root", "laptop")
            async with connected(url, secret) as tools:
                ran_by_panel: dict[str, list[str]] = {}
                ran_by_tool: dict[str, list[str]] = {}
                for collection, (by_panel, by_tool) in kept.items():
                    before = (await _stored(db, collection, by_panel.id))[
                        "_revision_id"
                    ]

                    # edit
                    edited = await edit_inline(
                        panel, collection, by_panel.id, {"qty": "1"}
                    )
                    assert edited["status"] == "saved", edited
                    ran_by_panel[collection + " edit"] = RAN[:]
                    RAN.clear()
                    changed = await _tool(
                        tools, "change", _change(collection, by_tool.id, qty=1)
                    )
                    assert changed["ok"] is True, changed
                    ran_by_tool[collection + " edit"] = RAN[:]
                    RAN.clear()
                    assert (await _stored(db, collection, by_panel.id))[
                        "qty"
                    ] == 1
                    assert (await _stored(db, collection, by_tool.id))[
                        "qty"
                    ] == 1
                    assert (await _stored(db, collection, by_panel.id))[
                        "_revision_id"
                    ] != before

                    # delete (the panel goes by object where the hooks run, by query elsewhere)
                    way = "object" if collection == "loud_books" else "query"
                    marked = await panel.post(
                        f"/c/{collection}/d/{by_panel.id}/delete",
                        data={"hard": "0", "confirm_word": ""},
                        headers=token_of(panel),
                    )
                    assert marked.status_code == 303
                    ran_by_panel[collection + " delete"] = RAN[:]
                    RAN.clear()
                    gone = await _tool(
                        tools,
                        "change",
                        _step(way, "delete", collection, by_tool.id),
                    )
                    assert gone["ok"] is True, gone
                    ran_by_tool[collection + " delete"] = RAN[:]
                    RAN.clear()
                    for ident in (by_panel.id, by_tool.id):
                        assert (await _stored(db, collection, ident))[
                            "_deleted_at"
                        ] is not None

                    # restore
                    back = await panel.post(
                        f"/c/{collection}/d/{by_panel.id}/restore",
                        headers=token_of(panel),
                    )
                    assert back.status_code == 303
                    ran_by_panel[collection + " restore"] = RAN[:]
                    RAN.clear()
                    again = await _tool(
                        tools,
                        "change",
                        _step(way, "restore", collection, by_tool.id),
                    )
                    assert again["ok"] is True, again
                    ran_by_tool[collection + " restore"] = RAN[:]
                    RAN.clear()
                    for ident in (by_panel.id, by_tool.id):
                        assert (await _stored(db, collection, ident))[
                            "_deleted_at"
                        ] is None

                # both surfaces ran the hooks of a collection that asks for them, and only those
                assert (
                    ran_by_panel
                    == ran_by_tool
                    == {
                        "loud_books edit": ["loud change"],
                        "loud_books delete": ["loud delete"],
                        "loud_books restore": ["loud restore"],
                        "quiet_books edit": [],
                        "quiet_books delete": [],
                        "quiet_books restore": [],
                    }
                )

                # a way by query runs no hook on either collection
                for collection, (_, by_tool) in kept.items():
                    quiet = await _tool(
                        tools,
                        "change",
                        {
                            "way": "query",
                            "step": "update",
                            "collection": collection,
                            "filter": {"_id": str(by_tool.id)},
                            "update": {"$set": {"qty": 5}},
                        },
                    )
                    assert quiet["ok"] is True, quiet
                    assert RAN == []

                # a value the model refuses is refused by both, in the same words
                for collection, (by_panel, by_tool) in kept.items():
                    refused_by_panel = await edit_inline(
                        panel, collection, by_panel.id, {"qty": "-1"}
                    )
                    refused_by_tool = await _tool(
                        tools,
                        "change",
                        _change(collection, by_tool.id, qty=-1),
                    )
                    assert refused_by_panel["status"] == "error"
                    assert refused_by_tool["ok"] is False
                    # the panel names the field beside the value, the tool wraps it in a sentence
                    for said in (
                        " ".join(refused_by_panel["errors"]),
                        refused_by_tool["error"],
                    ):
                        assert (
                            "qty: Input should be greater than or equal"
                            in said
                        )
                    assert (await _stored(db, collection, by_panel.id))[
                        "qty"
                    ] == 1
                    assert (await _stored(db, collection, by_tool.id))[
                        "qty"
                    ] == 5

                # a page opened before the tools changed the document gets a conflict, the tools' change stays
                by_panel, _ = kept["loud_books"]
                opened = await panel.get(f"/c/loud_books/d/{by_panel.id}")
                old = editable_fields(opened.text)["title"]["data-old"]
                changed = await _tool(
                    tools,
                    "change",
                    _change("loud_books", by_panel.id, title="from the tools"),
                )
                assert changed["ok"] is True, changed
                stale = await inline_edit(
                    panel,
                    "loud_books",
                    by_panel.id,
                    "title",
                    str(old),
                    "from the form",
                )
                assert stale["status"] == "conflict"
                assert stale["conflicts"] == [
                    {
                        "name": "title",
                        "current": "from the tools",
                        "null": False,
                    }
                ]
                assert (await _stored(db, "loud_books", by_panel.id))[
                    "title"
                ] == "from the tools"

        rows: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        async for row in (
            db[journal_collection(SERVICE_COLLECTION)]
            .find({"security": False})
            .sort("at", 1)
        ):
            rows.setdefault(
                (row["collection"], row["action"], row["via"]), []
            ).append(row)
        for collection in kept:
            for action, statuses in (
                ("change", ["done"]),
                ("delete", ["done"]),
                ("restore", ["done"]),
            ):
                panel_rows = rows[collection, action, "panel"]
                tool_rows = rows[collection, action, "mcp"]
                assert [r["status"] for r in panel_rows] == statuses
                # the panel refuses a value before any write; the
                # tool attempts the write, and its refusal is in the log as failed
                kept_tool_rows = statuses
                if action == "change":
                    kept_tool_rows = ["done", "failed"] + (
                        ["done"] if collection == "loud_books" else []
                    )
                assert [r["status"] for r in tool_rows] == kept_tool_rows
                for mine, theirs in zip(panel_rows, tool_rows, strict=False):
                    assert set(mine) == set(theirs)
                    for field in ("affected", "doc_total"):
                        assert mine[field] == theirs[field]
                    for field in ("way", "many"):
                        assert mine["detail"][field] == theirs["detail"][field]
                    # an edit is always by object; a delete and a restore are by
                    # object where the hooks run and by query elsewhere
                    way = "object"
                    if action != "change" and collection == "quiet_books":
                        way = "query"
                    assert mine["detail"]["way"] == way
                    assert (
                        mine["expires_at"] - mine["at"]
                        == theirs["expires_at"] - theirs["at"]
                    )
                    # a delete row keeps the field names of the document in
                    # detail.document, whoever deleted it
                    assert set(mine["detail"]) == set(theirs["detail"])
                    if action == "delete":
                        assert "document" in mine["detail"]
            (by_query,) = rows[collection, "update", "mcp"]
            assert by_query["detail"]["way"] == "query"
            assert (collection, "update", "panel") not in rows
