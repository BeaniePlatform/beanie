"""BEANI-2345 Stage 4 (one vocabulary): `Mode` is a named set of `Right`,
access/admin/mcp enforce `Right` directly, and `Principal.key` uses the
shared process-independent `stable_hash` helper."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import BaseModel
from starlette.requests import Request

from beanie import Document
from beanie._modes import Mode, RunMode
from beanie._odm.privileges import parse_privileges
from beanie._rights import DATA_RIGHTS, Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import TokenLimit
from beanie.exceptions import PolicyError, PolicySettingsError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._principal import COOKIE, PANEL, Principal
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._app import AdminState, PageRenderer
from beanie.platform.admin._common import collection_rights
from beanie.platform.admin._edit_pages import EditPages
from beanie.platform.admin._models import ModelCatalog
from beanie.platform.admin._security import KeyAuth
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Order(Document):
    item: str = ""
    qty: int = 0

    class Settings:
        name = "orders"


def _status(
    *privileges: tuple[dict[str, Any], list[str]],
) -> dict[str, Any]:
    return {
        "authInfo": {
            "authenticatedUsers": [{"user": "u", "db": "admin"}],
            "authenticatedUserPrivileges": [
                {"resource": resource, "actions": list(actions)}
                for resource, actions in privileges
            ],
        },
        "ok": 1,
    }


def _assert_policy_refusal(
    error: PolicyError,
    *,
    label: str,
    collection: str,
    held_rights: str,
) -> None:
    message = str(error)
    assert f"{label} is not among the rights you hold on '{collection}'" in (
        message
    ), message
    assert error.beanie_hint == (
        f"Your rights here: {held_rights}. Ask for the missing right."
    ), error.beanie_hint


def test_mode_rights_exact_sets_and_order() -> None:
    read_only = Mode.READ_ONLY.rights
    no_delete = Mode.NO_DELETE.rights
    full = Mode.FULL.rights

    assert read_only == frozenset(
        {Right.READ, Right.QUERY, Right.EXPORT, Right.HISTORY}
    )
    assert no_delete == read_only | {Right.CREATE, Right.EDIT}
    assert full == no_delete | {Right.DELETE}
    assert read_only < no_delete < full
    assert full == frozenset(DATA_RIGHTS)
    assert all(type(right) is Right for right in full)


def test_policy_require_and_rights_of_enforce_right_directly() -> None:
    ro_held = "Export, History, Query, View"
    nd_held = "Add, Change, Export, History, Query, View"

    ro = Policy(mode=Mode.READ_ONLY)
    assert ro.rights_of("orders") == Mode.READ_ONLY.rights
    assert all(type(r) is Right for r in ro.rights_of("orders"))
    ro.require("orders", Right.READ)
    ro.require("orders", Right.EXPORT)
    ro.require("orders", Right.HISTORY)

    with pytest.raises(PolicyError) as caught:
        ro.require("orders", Right.EDIT)
    _assert_policy_refusal(
        caught.value, label="Change", collection="orders", held_rights=ro_held
    )

    nd = Policy(mode=Mode.NO_DELETE)
    nd.require("orders", Right.CREATE)
    nd.require("orders", Right.EDIT)
    for forbidden, label in ((Right.DELETE, "Delete"),):
        with pytest.raises(PolicyError) as err:
            nd.require("orders", forbidden)
        _assert_policy_refusal(
            err.value, label=label, collection="orders", held_rights=nd_held
        )

    capped = Policy(
        mode=Mode.FULL,
        per_collection_mode=((Prefix("audit_"), Mode.READ_ONLY),),
    )
    assert capped.rights_of("audit_log") == Mode.READ_ONLY.rights
    with pytest.raises(PolicyError) as cap_err:
        capped.require("audit_log", Right.EDIT)
    _assert_policy_refusal(
        cap_err.value,
        label="Change",
        collection="audit_log",
        held_rights=ro_held,
    )

    with pytest.raises(PolicySettingsError) as settings_err:
        Policy(
            mode=Mode.READ_ONLY,
            per_collection_mode=((Prefix("orders_"), Mode.NO_DELETE),),
        )
    assert "no-delete" in str(settings_err.value)
    assert "above the policy mode (read-only)" in str(settings_err.value)
    assert (
        settings_err.value.beanie_hint
        == "Lower the mode of the pattern, or raise the policy mode."
    )

    reader_without_export_or_history = AccessRole(
        name="plain_reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.QUERY},
    )
    person_policy = Policy(
        mode=Mode.READ_ONLY,
        person=effective([reader_without_export_or_history]),
    )
    assert person_policy.rights_of("orders") == frozenset(
        {Right.READ, Right.QUERY}
    )
    for missing, label in (
        (Right.EXPORT, "Export"),
        (Right.HISTORY, "History"),
    ):
        with pytest.raises(PolicyError) as missing_err:
            person_policy.require("orders", missing)
        _assert_policy_refusal(
            missing_err.value,
            label=label,
            collection="orders",
            held_rights="Query, View",
        )


def test_privileges_granted_returns_right_sets() -> None:
    ro = parse_privileges(
        _status(({"db": "app", "collection": ""}, ["find"]))
    ).granted("app", ["orders"])
    assert ro is not None
    assert ro["orders"] == Mode.READ_ONLY.rights
    assert ro["*"] == Mode.READ_ONLY.rights
    assert all(type(r) is Right for r in ro["orders"])
    assert all(type(r) is Right for r in ro["*"])

    insert_only = parse_privileges(
        _status(({"db": "app", "collection": ""}, ["find", "insert"]))
    ).granted("app", ["orders"])
    assert insert_only is not None
    assert insert_only["orders"] == Mode.READ_ONLY.rights | {Right.CREATE}
    assert Right.EDIT not in insert_only["orders"]
    assert all(type(r) is Right for r in insert_only["orders"])

    remove_only = parse_privileges(
        _status(({"db": "app", "collection": ""}, ["find", "remove"]))
    ).granted("app", ["orders"])
    assert remove_only is not None
    assert remove_only["orders"] == Mode.READ_ONLY.rights | {Right.DELETE}
    assert all(type(r) is Right for r in remove_only["orders"])

    rw = parse_privileges(
        _status(
            ({"db": "app", "collection": ""}, ["find", "insert", "update"])
        )
    ).granted("app", ["orders"])
    assert rw is not None
    assert rw["orders"] == Mode.NO_DELETE.rights
    assert all(type(r) is Right for r in rw["orders"])

    full = parse_privileges(
        _status(
            (
                {"db": "app", "collection": ""},
                ["find", "insert", "update", "remove"],
            )
        )
    ).granted("app", ["orders"])
    assert full is not None
    assert full["orders"] == Mode.FULL.rights
    assert all(type(r) is Right for r in full["orders"])

    policy = Policy(mode=Mode.FULL)
    assert policy.rights_of("orders", ro) == Mode.READ_ONLY.rights
    assert policy.rights_of("unlisted_coll", ro) == Mode.READ_ONLY.rights
    for coll in ("orders", "unlisted_coll"):
        with pytest.raises(PolicyError) as grant_err:
            policy.require(coll, Right.CREATE, ro)
        _assert_policy_refusal(
            grant_err.value,
            label="Add",
            collection=coll,
            held_rights="Export, History, Query, View",
        )


async def test_data_service_collections_and_writes_enforce_right_directly() -> (
    None
):
    async with scratch_database("acc_one_vocab") as db:
        await init_on(db, Order)
        await db["orders"].insert_one({"item": "a", "qty": 1})

        nd_service = DataService(
            db, Policy(mode=Mode.NO_DELETE), models={"orders": Order}
        )
        listed = {c.name: c for c in await nd_service.collections()}
        assert listed["orders"].rights == Mode.NO_DELETE.rights
        assert all(type(r) is Right for r in listed["orders"].rights)

        assert len((await nd_service.find("orders")).documents) == 1
        assert (
            len(
                (
                    await nd_service.aggregate(
                        "orders", [{"$match": {"item": "a"}}]
                    )
                ).documents
            )
            == 1
        )
        await nd_service.insert("orders", [{"item": "b", "qty": 2}])
        await nd_service.update(
            "orders", {"item": "b"}, {"$set": {"qty": 3}}, expected_count=1
        )
        with pytest.raises(PolicyError) as del_err:
            await nd_service.delete("orders", {"item": "b"}, expected_count=1)
        _assert_policy_refusal(
            del_err.value,
            label="Delete",
            collection="orders",
            held_rights="Add, Change, Export, History, Query, View",
        )
        insert_only = AccessRole(
            name="adder",
            mode=Mode.NO_DELETE,
            collections=Collections.SELECTED,
            select=(Name("orders"),),
            rights={Right.READ, Right.QUERY, Right.CREATE},
        )
        role_service = DataService(
            db,
            Policy(mode=Mode.FULL, person=effective([insert_only])),
            models={"orders": Order},
        )
        await role_service.insert("orders", [{"item": "c", "qty": 4}])
        with pytest.raises(PolicyError) as upd_err:
            await role_service.update(
                "orders", {"item": "c"}, {"$set": {"qty": 5}}, expected_count=1
            )
        _assert_policy_refusal(
            upd_err.value,
            label="Change",
            collection="orders",
            held_rights="Add, Query, View",
        )


async def test_mcp_toolbox_uses_mode_rights_and_reports_right_names() -> None:
    async with scratch_database("mcp_one_vocab") as db:
        await init_on(db, Order)
        await db["orders"].insert_one({"item": "a"})

        ro_box = Toolbox(
            DataService(
                db, Policy(mode=Mode.READ_ONLY), models={"orders": Order}
            )
        )
        assert "change" not in {t.name for t in ro_box.tools()}
        overview = await ro_box.call("describe", {})
        assert overview["ok"] is True
        assert overview["collections"][0]["can"] == sorted(
            r.value for r in Mode.READ_ONLY.rights
        )

        nd_box = Toolbox(
            DataService(
                db, Policy(mode=Mode.NO_DELETE), models={"orders": Order}
            )
        )
        nd_change = next(t for t in nd_box.tools() if t.name == "change")
        assert "'update'" in nd_change.description
        assert "'delete'" not in nd_change.description
        assert "'restore'" not in nd_change.description

        full_box = Toolbox(
            DataService(db, Policy(mode=Mode.FULL), models={"orders": Order})
        )
        full_change = next(t for t in full_box.tools() if t.name == "change")
        assert "'delete'" in full_change.description
        assert "'restore'" in full_change.description


async def test_admin_collection_rights_and_edit_pages_enforce_right_directly() -> (
    None
):
    async with scratch_database("adm_one_vocab") as db:
        await init_on(db, Order)
        await db["orders"].insert_one({"item": "a"})
        service = DataService(
            db, Policy(mode=Mode.NO_DELETE), models={"orders": Order}
        )
        held = await collection_rights(service, "orders")
        assert held == Mode.NO_DELETE.rights
        assert all(type(r) is Right for r in held)

        config = AdminConfig(key="one-vocab-test-key", mode=Mode.NO_DELETE)
        state = AdminState(
            config=config,
            database=db,
            models=ModelCatalog.build([Order], {Order: ModelAdmin}),
        )
        render = PageRenderer(
            state, config, KeyAuth(config.key), RunMode.LOCAL
        )
        pages = EditPages(state, render)
        request = Request(
            {"type": "http", "method": "GET", "path": "/", "headers": []}
        )

        allowed_service, refusal = await pages.opened(
            request, "orders", Right.EDIT
        )
        assert allowed_service is not None
        assert refusal is None

        denied_service, denied = await pages.opened(
            request, "orders", Right.DELETE
        )
        assert denied_service is None
        assert denied is not None
        assert denied.status_code == 403
        denied_body = bytes(denied.body).decode()
        assert "This is not allowed here" in denied_body
        assert (
            "Delete is not among the rights you hold on &#39;orders&#39;. "
            "Your rights here: Add, Change, Export, History, Query, View. "
            "Ask for the missing right."
        ) in denied_body

        missing_service, missing = await pages.opened(
            request, "ghosts", Right.EDIT
        )
        assert missing_service is None
        assert missing is not None
        assert missing.status_code == 404
        assert "There is no such collection" in bytes(missing.body).decode()


def test_stable_hash_and_principal_key_deterministic_across_hash_seeds() -> (
    None
):
    from beanie._hash import stable_hash

    @dataclass(frozen=True)
    class Tag:
        name: str
        flags: frozenset[str]

    @dataclass(frozen=True)
    class ScopedTarget:
        matcher: Name | Prefix

    class OrderTag(BaseModel):
        label: str

    class InvoiceTag(BaseModel):
        label: str

    first = stable_hash(
        {"b": 2, "a": 1},
        frozenset({"x", "y"}),
        Tag("t", frozenset({"p", "q"})),
    )
    second = stable_hash(
        {"a": 1, "b": 2},
        frozenset({"y", "x"}),
        Tag("t", frozenset({"q", "p"})),
    )
    assert len(first) == 64
    assert first == second
    assert first != stable_hash({"a": 1, "b": 3})
    assert stable_hash(Name("orders")) != stable_hash(Prefix("orders"))
    assert stable_hash(ScopedTarget(Name("orders"))) != stable_hash(
        ScopedTarget(Prefix("orders"))
    )
    assert stable_hash(OrderTag(label="urgent")) != stable_hash(
        InvoiceTag(label="urgent")
    )

    role_by_name = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.QUERY},
    )
    role_by_prefix = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Prefix("orders"),),
        rights={Right.READ, Right.QUERY},
    )
    assert (
        Principal.of("ann", [role_by_name]).key
        != Principal.of("ann", [role_by_prefix]).key
    )

    role = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"), Prefix("inv_")),
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.EXPORT,
        },
    )
    limit = TokenLimit(
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.QUERY, Right.EDIT},
        collections=(Name("orders"),),
    )
    who = Principal.of("ann", [role], limit=limit)
    assert who.key == stable_hash("ann", (role,), limit, PANEL, COOKIE, None)

    script = (
        "from beanie._modes import Mode; "
        "from beanie._rights import Right; "
        "from beanie._rights_patterns import Name, Prefix; "
        "from beanie.platform.access import AccessRole, Collections, Principal; "
        "from beanie.auth import TokenLimit; "
        "role = AccessRole(name='editor', mode=Mode.NO_DELETE, "
        "collections=Collections.SELECTED, "
        "select=(Name('orders'), Prefix('inv_')), "
        "rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT, Right.EXPORT}); "
        "limit = TokenLimit(mode=Mode.NO_DELETE, "
        "rights={Right.READ, Right.QUERY, Right.EDIT}, "
        "collections=(Name('orders'),)); "
        "print(Principal.of('ann', [role], limit=limit).key)"
    )
    outputs = []
    for seed in ("1", "99999"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        outputs.append(proc.stdout.strip())
    assert outputs[0] == outputs[1] == who.key
