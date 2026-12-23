"""Scenarios where the admin panel and the MCP server share a rule: one implementation, one behaviour."""

from __future__ import annotations

import html
import json
import re
import uuid
from typing import Any

import pytest
from pydantic import Field

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.actions import SaveChanges, before_event
from beanie.fields import Sensitive
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._sessions import login_csrf
from beanie.platform.mcp import McpConfig
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    open_admin_client,
)
from tests.support.admin_flow import TOKEN, edit_inline
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, connected, serving

pytestmark = pytest.mark.scenario

RAN: list[str] = []
"""The hooks that ran, in order."""

ALL = "*:view,query,add,change,delete"


class HookedLedger(Document):
    title: str = ""
    qty: int = 0

    class Settings:
        name = "hooked_ledger"
        use_state_management = True

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("hooked")
        if self.title == "forbidden":
            raise ValueError("secret-msg")


class QuietLedger(Document):
    title: str = ""
    qty: int = 0

    class Settings:
        name = "quiet_ledger"
        use_state_management = True

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("quiet")
        if self.title == "forbidden":
            raise ValueError("secret-msg")


class HookedAdmin(ModelAdmin):
    run_hooks = True


async def test_mcp_66_the_panel_and_the_tools_run_hooks_by_the_same_switch_and_say_the_same_about_a_failing_hook() -> (
    None
):
    async with scratch_database("mcp_parity_hooks") as db:
        await init_on(db, HookedLedger, QuietLedger, skip_indexes=True)
        hooked = await HookedLedger(title="first").insert()
        quiet = await QuietLedger(title="first").insert()
        RAN.clear()
        box = LocalAssistant(
            db,
            ALL,
            models=[HookedLedger, QuietLedger],
            collections={"hooked_ledger": CollectionRules(run_hooks=True)},
        )

        def tool(collection: str, ident: Any, **values: Any) -> dict[str, Any]:
            return {
                "way": "object",
                "step": "change",
                "collection": collection,
                "filter": {"_id": str(ident)},
                "set": values,
            }

        async with open_admin_client(
            db,
            models=[HookedLedger, QuietLedger],
            registry={HookedLedger: HookedAdmin},
        ) as panel:
            # the switch is on for one collection: both surfaces run its hooks
            by_panel = await edit_inline(
                panel, "hooked_ledger", hooked.id, {"qty": "1"}
            )
            assert by_panel["status"] == "saved", by_panel
            assert RAN == ["hooked"]
            RAN.clear()
            by_tool = await box.call(
                "change", tool("hooked_ledger", hooked.id, qty=2)
            )
            assert by_tool["ok"] is True, by_tool
            assert RAN == ["hooked"]
            RAN.clear()

            # the switch is off for the other: neither surface runs its hooks
            by_panel = await edit_inline(
                panel, "quiet_ledger", quiet.id, {"qty": "1"}
            )
            assert by_panel["status"] == "saved", by_panel
            by_tool = await box.call(
                "change", tool("quiet_ledger", quiet.id, qty=2)
            )
            assert by_tool["ok"] is True, by_tool
            assert RAN == []
            stored = await db["quiet_ledger"].find_one({"_id": quiet.id})
            assert stored is not None
            assert stored["qty"] == 2

            # a hook that raises: the same words, and not the text of the hook
            refused_by_panel = await edit_inline(
                panel, "hooked_ledger", hooked.id, {"title": "forbidden"}
            )
            refused_by_tool = await box.call(
                "change", tool("hooked_ledger", hooked.id, title="forbidden")
            )
        assert refused_by_panel["status"] == "error"
        assert refused_by_tool["ok"] is False
        said = refused_by_tool["error"]
        assert (
            said == "a hook of 'HookedLedger' stopped the write (ValueError)"
        )
        panel_said = " ".join(refused_by_panel["errors"])
        assert said in panel_said
        assert refused_by_tool["hint"] in panel_said
        assert "secret-msg" not in panel_said
        assert "secret-msg" not in str(refused_by_tool)
        row = await db["hooked_ledger"].find_one({"_id": hooked.id})
        assert row is not None
        assert row["title"] == "first"
        assert row["qty"] == 2


class Product(Document):
    title: str = ""

    class Settings:
        name = "products"


class Person(Document):
    name: str = ""
    pin: Sensitive[str] = Sensitive("")

    class Settings:
        name = "people"


class AuditLog(Document):
    what: str = ""

    class Settings:
        name = "audit_log"


def _words(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(page)))


async def test_mcp_67_the_panel_and_the_tools_list_and_refuse_the_same_collections() -> (
    None
):
    password = "a long password"
    async with scratch_database("mcp_parity_visible") as db:
        models: list[type[Document]] = [Product, Person, AuditLog]
        await init_on(db, *models, skip_indexes=True)
        for model in models:
            await model().insert()
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        reader = AccessRole(
            name="reader",
            mode=Mode.READ_ONLY,
            collections=Collections.NON_SENSITIVE,
            exclude=(Name("audit_log"),),
            rights={Right.READ, Right.QUERY},
        )
        shelf = AccessRole(
            name="shelf",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("products"),),
            rights={Right.READ},
        )
        await accounts.create_role(reader)
        await accounts.create_role(shelf)
        await accounts.create_user(
            "ann", [reader.name, shelf.name], password=password
        )
        secret, _ = await accounts.create_token("ann", "laptop")

        config = AdminConfig(
            run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
        )
        async with open_admin_client(
            db, config=config, signed_in=False, models=models
        ) as panel:
            signed = await panel.post(
                "/login",
                data={"username": "ann", "password": password},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert signed.status_code == 303
            home = await panel.get("/")
            panel_names = set(re.findall(r"/c/([A-Za-z_]+)", home.text))
            panel_pages = {
                name: await panel.get(f"/c/{name}")
                for name in ("products", "people", "audit_log", "nothing")
            }

        async with (
            serving(
                db,
                McpConfig(mode=Mode.READ_ONLY, run=RunMode.SERVER),
                MemoryAudit(),
                models=models,
            ) as (url, _),
            connected(url, secret) as session,
        ):
            described = json.loads(
                (await session.call_tool("describe", {})).content[0].text
            )
            tool_answers = {
                name: json.loads(
                    (
                        await session.call_tool(
                            "query", {"collection": name, "pipeline": []}
                        )
                    )
                    .content[0]
                    .text
                )
                for name in ("products", "people", "audit_log", "nothing")
            }

        # both list the one collection the two roles allow together
        assert panel_names == {"products"}
        assert [c["name"] for c in described["collections"]] == ["products"]
        assert panel_pages["products"].status_code == 200
        assert tool_answers["products"]["ok"] is True
        assert [d["title"] for d in tool_answers["products"]["documents"]] == [
            ""
        ]

        # both refuse a collection that is hidden exactly as one that is not there
        for hidden in ("people", "audit_log"):
            absent = panel_pages["nothing"]
            shut = panel_pages[hidden]
            assert shut.status_code == absent.status_code == 404
            assert _words(shut.text).replace(hidden, "X") == _words(
                absent.text
            ).replace("nothing", "X")
            refused = tool_answers[hidden]
            missing = tool_answers["nothing"]
            assert refused["ok"] is missing["ok"] is False
            assert refused["error"].replace(hidden, "X") == missing[
                "error"
            ].replace("nothing", "X")
            assert refused["hint"] == missing["hint"]
        assert tool_answers["people"]["error"] == (
            "the collection 'people' is not available under this policy"
        )
        assert "pin" not in str(tool_answers)


class Parcel(Document):
    label: str = ""

    class Settings:
        name = "parcels"
        use_soft_delete = True


class UuidDoc(Document):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    label: str = ""

    class Settings:
        name = "uuid_docs"


class IntDoc(Document):
    id: int
    label: str = ""

    class Settings:
        name = "int_docs"


class StrDoc(Document):
    id: str
    label: str = ""

    class Settings:
        name = "str_docs"


async def test_mcp_68_the_panel_and_the_tools_read_every_id_kind_and_refuse_a_hard_delete_alike() -> (
    None
):
    async with scratch_database("mcp_parity_ids") as db:
        models: list[type[Document]] = [Parcel, UuidDoc, IntDoc, StrDoc]
        await init_on(db, *models, skip_indexes=True)
        parcel = await Parcel(label="p").insert()
        unique = await UuidDoc(label="u").insert()
        await IntDoc(id=7, label="i").insert()
        await StrDoc(id="abc", label="s").insert()
        ids = {
            "parcels": (str(parcel.id), "p"),
            "uuid_docs": (str(unique.id), "u"),
            "int_docs": ("7", "i"),
            "str_docs": ("abc", "s"),
        }
        shown = {
            "parcels": str(parcel.id),
            "uuid_docs": str(unique.id),
            "int_docs": 7,
            "str_docs": "abc",
        }
        box = LocalAssistant(
            db, "*:view,query,add,change,delete", models=models, mode=Mode.FULL
        )
        async with open_admin_client(
            db, config=AdminConfig(key=KEY, mode=Mode.FULL), models=models
        ) as panel:
            # one plain string finds the row of every kind of id on both surfaces
            for collection, (ident, label) in ids.items():
                jumped = await panel.get("/jump", params={"go": ident})
                assert jumped.status_code == 303
                assert (
                    jumped.headers["location"] == f"/c/{collection}/d/{ident}"
                )
                read = await box.call(
                    "query",
                    {
                        "collection": collection,
                        "pipeline": [{"$match": {"_id": ident}}],
                    },
                )
                assert [d["label"] for d in read["documents"]] == [label]
                assert read["documents"][0]["_id"] == shown[collection]

            # a soft delete hides the row from default reads on both surfaces
            second = await Parcel(label="q").insert()
            marked = await panel.post(
                f"/c/parcels/d/{parcel.id}/delete",
                data={"hard": "0", "confirm_word": ""},
                headers=TOKEN,
            )
            assert marked.status_code == 303
            listing = await panel.get("/c/parcels")
            assert str(parcel.id) not in listing.text
            assert str(second.id) in listing.text
            tools_read = await box.call(
                "query", {"collection": "parcels", "pipeline": []}
            )
            assert [d["label"] for d in tools_read["documents"]] == ["q"]
            with_deleted = await box.call(
                "query",
                {
                    "collection": "parcels",
                    "pipeline": [],
                    "with_deleted": True,
                },
            )
            assert sorted(d["label"] for d in with_deleted["documents"]) == [
                "p",
                "q",
            ]

            # a hard delete is refused with the same words on both surfaces
            refused_by_panel = await panel.post(
                f"/c/parcels/d/{second.id}/delete",
                data={"hard": "1", "confirm_word": "delete"},
                headers=TOKEN,
            )
            refused_by_tool = await box.call(
                "change",
                {
                    "way": "object",
                    "step": "delete",
                    "collection": "parcels",
                    "filter": {"_id": str(second.id)},
                    "hard": True,
                },
            )
        assert refused_by_panel.status_code == 400
        assert refused_by_tool == {
            "ok": False,
            "error": "a hard delete of a soft delete collection is off on "
            "this server",
            "hint": "Mark the rows as deleted (without hard), or set "
            "allow_hard_delete in the policy.",
        }
        said = _words(refused_by_panel.text)
        assert refused_by_tool["error"] in said
        assert refused_by_tool["hint"] in said
        assert await db["parcels"].count_documents({}) == 2
