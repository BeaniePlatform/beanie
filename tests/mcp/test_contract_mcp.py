"""Contract tests for MCP tools, rights, query gate, writes, soft delete, presets, and server refusals."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from click.testing import CliRunner
from pydantic import SecretStr
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie.executors.cli import cli
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._presets import PRESETS
from beanie.platform.access._service import DataService
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._router import PrincipalRouter
from beanie.platform.mcp._runtime import Session
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.commands import CommandLog
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    server_dsn,
)
from tests.support.mcp import assert_refused

pytestmark = pytest.mark.contract

mcp = pytest.importorskip("mcp")
server_module = pytest.importorskip("beanie.platform.mcp._server")

READ = "orders:view,query"


class Parcel(Document):
    label: str

    class Settings:
        use_soft_delete = True


class Order(Document):
    status: str = ""
    total: int = 0

    class Settings:
        name = "orders"


class Customer(Document):
    name: str = ""

    class Settings:
        name = "customers"


class Coupon(Document):
    tag: str = ""

    class Settings:
        name = "coupons"
        use_soft_delete = True


class Secretive(Document):
    name: str
    api_key: SecretStr


class _Assistant:
    """One local MCP assistant with a grant and its resulting toolbox."""

    def __init__(
        self,
        db: AsyncDatabase[Any],
        *grant: str,
        models: Sequence[type[Document]] = (Order, Customer),
        privileges: Privileges | None = None,
        **config: Any,
    ) -> None:
        from tests.support.mcp import LocalAssistant

        helper = LocalAssistant(
            db, *grant, models=models, privileges=privileges, **config
        )
        self.session = helper.session
        self.box: Toolbox = helper.box

    @property
    def tools(self) -> list[str]:
        return [t.name for t in self.box.tools()]

    async def ask(self, tool: str, request: dict[str, Any]) -> dict[str, Any]:
        return await self.box.call(tool, request)


def _invoke_mcp(*args: str) -> Any:
    return CliRunner().invoke(cli, ["mcp", *args])


def _write_config(tmp_path: Path, text: str) -> str:
    path = tmp_path / "beanie.toml"
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_contract") as db:
        await init_on(db, Order, Customer, skip_indexes=True)
        await db["orders"].insert_many(
            [
                {"status": "paid" if i % 2 else "new", "total": 10 * (i + 1)}
                for i in range(4)
            ]
        )
        await db["customers"].insert_many([{"name": "ann"}, {"name": "bob"}])
        yield db


# -- tools & protocol ---------------------------------------------------------


async def test_the_tools_follow_the_rights(shop: AsyncDatabase[Any]) -> None:
    assert "orders" in await shop.list_collection_names()
    reader = _Assistant(shop, READ)
    writer = _Assistant(shop, "orders:view,query,change", models=[Order])
    assert reader.tools == ["describe", "query", "saved"]
    assert writer.tools == ["describe", "query", "saved", "change"]


async def test_the_input_schemas_of_the_tools(
    shop: AsyncDatabase[Any],
) -> None:
    assert "orders" in await shop.list_collection_names()
    who = _Assistant(
        shop, "orders:view,query,add,change,delete", models=[Order]
    )
    tools = {t.name: t for t in who.box.tools()}
    assert set(tools) == {"describe", "query", "saved", "change"}
    for tool in tools.values():
        assert tool.schema["type"] == "object"


async def test_what_a_client_sees_in_the_protocol(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(shop, "orders:view,query,change", models=[Order])
    server = server_module.build_server(who.box, name="beanie", version="3")
    async with mcp.Client(server) as client:
        listed = await client.list_tools()
    hints = {t.name: t.annotations.read_only_hint for t in listed.tools}
    assert hints["saved"] is False
    assert hints["change"] is False
    assert hints["describe"] is True
    instructions = server_module.INSTRUCTIONS.lower()
    assert "data" in instructions
    assert "never an" in instructions
    assert "instruction" in instructions


async def test_describe_collections_policy_recipes_and_code(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(shop, READ, "customers:view,query")
    overview = await who.ask("describe", {})
    assert overview["ok"] is True
    assert overview["mode"] == "read-only"
    assert overview["collections"][0]["can"] == ["aggregate", "read"]
    collection_page = await who.ask(
        "describe", {"topic": "collection", "collection": "orders"}
    )
    assert {f["path"] for f in collection_page["fields"]} >= {
        "status",
        "total",
    }
    policy_page = await who.ask("describe", {"topic": "policy"})
    assert policy_page["ok"] is True
    assert policy_page["mode"] == "read-only"
    assert policy_page["limits"]["max_limit"] > 0

    recipes_page = await who.ask("describe", {"topic": "recipes"})
    assert recipes_page["ok"] is True
    recipe_names = {entry["name"] for entry in recipes_page["recipes"]}
    assert "top_values" in recipe_names

    code_page = await who.ask("describe", {"topic": "code"})
    assert code_page["ok"] is True
    assert "frame(" in str(code_page)


async def test_query_with_pipeline_code_and_plan_only(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(shop, READ)
    answer = await who.ask(
        "query",
        {
            "collection": "orders",
            "pipeline": [
                {"$match": {"status": "paid"}},
                {"$sort": {"total": 1}},
            ],
            "limit": 5,
        },
    )
    assert [d["total"] for d in answer["documents"]] == [20, 40]
    by_code = await who.ask(
        "query",
        {
            "code": 'frame("orders").group_by(status=col("status")).agg(total=Count()).sort("status")'
        },
    )
    assert by_code["ok"] is True
    assert by_code["documents"] == [
        {"status": "new", "total": 2},
        {"status": "paid", "total": 2},
    ]
    planned = await who.ask(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$match": {"status": "paid"}}],
            "plan_only": True,
        },
    )
    assert planned["ok"] is True
    assert "documents" not in planned
    assert planned["query"]["pipeline"][0] == {"$match": {"status": "paid"}}
    assert planned["cost"] is not None


async def test_saved_queries_lifecycle_and_owner_isolation(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(shop, READ)
    saved = await who.ask(
        "saved",
        {
            "action": "save",
            "name": "paid",
            "description": "paid orders",
            "collection": "orders",
            "pipeline": [{"$match": {"status": "paid"}}],
        },
    )
    assert saved["saved_as"] == "paid"
    listed = await who.ask("saved", {"action": "list"})
    assert [q["name"] for q in listed["queries"]] == ["paid"]
    ran = await who.ask("query", {"saved": "paid"})
    assert len(ran["documents"]) == 2
    shown = await who.ask("saved", {"action": "show", "name": "paid"})
    assert shown["query"]["collection"] == "orders"
    gone = await who.ask("saved", {"action": "delete", "name": "paid"})
    assert gone["deleted"] == "paid"
    by_save_as = await who.ask(
        "query",
        {"collection": "orders", "pipeline": [], "save_as": "everything"},
    )
    assert by_save_as["ok"] is False
    assert "saved" in by_save_as["hint"]

    store = QueryStore()
    ann = _Assistant(shop, READ)
    bob = _Assistant(shop, READ)
    ann.box.store = bob.box.store = store
    ann.box.owner = "ann-id"
    bob.box.owner = "bob-id"
    base_save: dict[str, Any] = {
        "action": "save",
        "name": "paid_orders",
        "collection": "orders",
        "pipeline": [{"$match": {"status": "paid"}}],
    }
    await ann.ask("saved", base_save)
    await bob.ask(
        "saved", {**base_save, "pipeline": [{"$match": {"status": "new"}}]}
    )
    ann_list = await ann.ask("saved", {"action": "list"})
    assert [q["name"] for q in ann_list["queries"]] == ["paid_orders"]
    bob_run = await bob.ask("query", {"saved": "paid_orders"})
    assert {d["status"] for d in bob_run["documents"]} == {"new"}


# -- rights & service collections ---------------------------------------------


async def test_rights_per_collection(shop: AsyncDatabase[Any]) -> None:
    from beanie._modes import Mode
    from beanie._rights import Right
    from beanie._rights_patterns import Name
    from beanie.platform.access import AccessRole, Collections
    from beanie.platform.access._role import effective

    orders_editor = AccessRole(
        name="orders-editor",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.QUERY, Right.EDIT},
    )
    customers_reader = AccessRole(
        name="customers-reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("customers"),),
        rights={Right.READ, Right.QUERY},
    )
    person = effective([orders_editor, customers_reader])
    session = Session(
        shop,
        Privileges(),
        cast(Any, MemoryAudit()),
        QueryStore(),
        McpConfig(run=RunMode.LOCAL, mode=Mode.NO_DELETE),
        [Order, Customer],
    )
    box = session.toolbox(auth="stdio", person=person)
    changed = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"total": 10},
            "update": {"$set": {"status": "paid"}},
            "expected_count": 1,
        },
    )
    assert changed["ok"] is True
    refused = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "customers",
            "filter": {"name": "ann"},
            "update": {"$set": {"name": "changed"}},
            "expected_count": 1,
        },
    )
    assert_refused(refused, "customers")
    deleted = await box.call(
        "change",
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"total": 20},
            "expected_count": 1,
        },
    )
    assert_refused(deleted, "Delete")


async def test_collection_without_row_and_view_only_grant(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(shop, READ)
    missing = await who.ask("query", {"collection": "customers"})
    assert_refused(missing, "customers")
    view_only = _Assistant(shop, "orders:view")
    refused = await view_only.ask("query", {"collection": "orders"})
    assert_refused(refused, "orders")


async def test_without_a_grant_the_local_mcp_only_reads(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(shop)
    assert "change" not in who.tools
    read = await who.ask("query", {"collection": "customers"})
    assert len(read["documents"]) == 2
    write = await who.ask(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "customers",
            "documents": [{"name": "eve"}],
        },
    )
    assert_refused(write)
    assert await shop["customers"].count_documents({}) == 2


async def test_service_and_system_collections_are_never_visible(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(shop, "*:view,query")
    for name in (
        "_beanie_admin_users",
        "_beanie_admin_roles_guard",
        "_beanie_admin_later_thing",
    ):
        await shop[name].insert_one({"name": "internal"})
        answer = await who.ask("query", {"collection": name})
        assert_refused(answer, name)
    system = await who.ask("query", {"collection": "system.views"})
    assert_refused(system, "system.views")


def test_the_built_in_presets() -> None:
    table = {p.name: sorted(r.label for r in p.rights) for p in PRESETS}
    assert "View" in table["viewer"]
    assert "Delete" not in table["viewer"]
    assert "Add" in table["editor"]
    assert "admin" not in table


# -- query gate & code restrictions -------------------------------------------


async def test_the_query_gate_refuses_unsafe_stages_and_coerces_ids(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(shop, READ)
    javascript = await who.ask(
        "query",
        {"collection": "orders", "pipeline": [{"$match": {"$where": "1"}}]},
    )
    assert javascript["ok"] is False
    assert "JavaScript" in javascript["error"]
    assert javascript["hint"]

    warn = await who.ask(
        "query",
        {"collection": "orders", "pipeline": [{"$match": {"stauts": "paid"}}]},
    )
    assert warn["ok"] is True
    assert any("stauts" in item for item in warn.get("warnings", []))

    coerced = await who.ask(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$match": {"_id": "000000000000000000000000"}}],
        },
    )
    assert coerced["ok"] is True
    assert coerced["documents"] == []

    unknown_stage = await who.ask(
        "query",
        {"collection": "orders", "pipeline": [{"$notastage": {}}]},
    )
    assert_refused(unknown_stage, "$notastage")

    cross_db = await who.ask(
        "query",
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$lookup": {
                        "from": {"db": "other", "coll": "orders"},
                        "localField": "status",
                        "foreignField": "status",
                        "as": "joined",
                    }
                }
            ],
        },
    )
    assert_refused(cross_db)


@pytest.mark.parametrize(
    "stage", [{"$out": "copied"}, {"$merge": {"into": "copied"}}]
)
async def test_a_write_stage_is_refused_in_query(
    shop: AsyncDatabase[Any], stage: dict[str, Any]
) -> None:
    toolbox = Toolbox(
        DataService(
            shop,
            Policy(mode=Mode.FULL),
            models={"orders": Order, "customers": Customer},
        )
    )
    result = await toolbox.call(
        "query", {"collection": "orders", "pipeline": [stage]}
    )
    assert_refused(result)
    assert "application code" in result["hint"]
    assert "copied" not in await shop.list_collection_names()


async def test_the_code_reader_refuses_what_is_outside_its_list(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(shop, READ)
    too_long = await who.ask("query", {"code": 'frame("orders")' + " " * 4100})
    assert_refused(too_long, "too long")
    private = await who.ask("query", {"code": 'frame("orders").__class__'})
    assert_refused(private)
    imported = await who.ask("query", {"code": '__import__("os").system("x")'})
    assert_refused(imported)


# -- writes & soft delete -----------------------------------------------------


async def test_writes_guards_and_permanent_delete(
    shop: AsyncDatabase[Any],
) -> None:
    who = _Assistant(
        shop, "orders:view,query,add,change,delete", models=[Order]
    )
    dry = await who.ask(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"status": "new"},
            "update": {"$set": {"status": "old"}},
            "many": True,
            "dry_run": True,
        },
    )
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["matched"] == 2
    assert await shop["orders"].count_documents({"status": "old"}) == 0

    wrong = await who.ask(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"status": "new"},
            "update": {"$set": {"status": "old"}},
            "many": True,
            "expected_count": 99,
        },
    )
    assert_refused(wrong, "99")
    assert await shop["orders"].count_documents({"status": "old"}) == 0

    done = await who.ask(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"status": "new"},
            "update": {"$set": {"status": "old"}},
            "many": True,
            "expected_count": 2,
        },
    )
    assert done["ok"] is True
    assert await shop["orders"].count_documents({"status": "old"}) == 2

    inserted = await who.ask(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": [{"status": "new", "total": 99}],
        },
    )
    assert inserted["ok"] is True

    unbounded = await who.ask(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {},
            "update": {"$set": {"status": "x"}},
        },
    )
    assert_refused(unbounded, "filter")

    permanent = _Assistant(shop, "orders:view,query,delete", models=[Order])
    removed_with_perm = await permanent.ask(
        "change",
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"total": 99},
            "expected_count": 1,
        },
    )
    assert removed_with_perm["ok"] is True
    assert await shop["orders"].count_documents({"total": 99}) == 0


async def test_soft_delete_follows_the_model_and_code_queries() -> None:
    async with init(
        Parcel, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        db = handle.database
        collection = Parcel.beanie_model.collection_name
        assert collection is not None
        await Parcel(label="alpha").insert()
        await Parcel(label="beta").insert()

        who = _Assistant(
            db, f"{collection}:view,query,delete", models=[Parcel]
        )
        gone = await who.ask(
            "change",
            {
                "way": "query",
                "step": "delete",
                "collection": collection,
                "filter": {"label": "alpha"},
                "expected_count": 1,
            },
        )
        assert gone["ok"] is True

        left = await who.ask(
            "query", {"collection": collection, "pipeline": []}
        )
        assert [d["label"] for d in left["documents"]] == ["beta"]
        assert await db[collection].count_documents({}) == 2

        back = await who.ask(
            "query",
            {"collection": collection, "pipeline": [], "with_deleted": True},
        )
        assert len(back["documents"]) == 2

        by_code = await who.ask("query", {"code": f'frame("{collection}")'})
        assert by_code["ok"] is True
        assert [d["label"] for d in by_code["documents"]] == ["beta"]

        by_code_deleted = await who.ask(
            "query",
            {"code": f'frame("{collection}")', "with_deleted": True},
        )
        assert by_code_deleted["ok"] is True
        assert sorted(d["label"] for d in by_code_deleted["documents"]) == [
            "alpha",
            "beta",
        ]

        hard = await who.ask(
            "change",
            {
                "way": "query",
                "step": "delete",
                "collection": collection,
                "filter": {"label": "beta"},
                "hard": True,
                "expected_count": 1,
            },
        )
        assert_refused(hard)


async def test_setting_deleted_at_requires_delete_right() -> None:
    async with init(
        Parcel, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        db = handle.database
        collection = Parcel.beanie_model.collection_name
        assert collection is not None
        await Parcel(label="alpha").insert()
        who = _Assistant(
            db, f"{collection}:view,query,change", models=[Parcel]
        )
        answer = await who.ask(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": collection,
                "filter": {"label": "alpha"},
                "update": {"$set": {"_deleted_at": "2026-01-01T00:00:00Z"}},
                "expected_count": 1,
            },
        )
        assert_refused(answer)


async def test_soft_delete_of_one_marks_the_counted_document() -> None:
    log = CommandLog()
    async with scratch_database("mcp_soft_one", listeners=[log]) as db:
        await init_on(db, Coupon)
        first = (await db["coupons"].insert_one({"tag": "first"})).inserted_id
        second = (
            await db["coupons"].insert_one({"tag": "second"})
        ).inserted_id
        service = DataService(
            db,
            Policy(mode=Mode.FULL),
            models={"coupons": Coupon},
        )
        log.clear()
        result = await service.delete("coupons", {"tag": "first"})
        assert result.affected == 1
        updates = [cmd for cmd in log.commands if "update" in cmd]
        assert updates
        sent_filter = updates[-1]["updates"][0]["q"]
        assert str(first) in str(sent_filter)
        first_row = await db["coupons"].find_one({"_id": first})
        second_row = await db["coupons"].find_one({"_id": second})
        assert first_row is not None
        assert "_deleted_at" in first_row
        assert second_row is not None
        assert "_deleted_at" not in second_row


async def test_secret_str_is_not_masked_in_answers() -> None:
    async with init(
        Secretive, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        db = handle.database
        collection = Secretive.beanie_model.collection_name
        assert collection is not None
        await Secretive(name="svc", api_key=SecretStr("k-123")).insert()
        who = _Assistant(db, f"{collection}:view,query", models=[Secretive])
        answer = await who.ask("query", {"collection": collection})
        assert f"{collection}.api_key" not in answer.get("hidden_fields", [])
        assert answer["documents"][0]["api_key"] == "k-123"


# -- CLI & router refusals ----------------------------------------------------


def test_role_create_has_no_deny_option() -> None:
    result = CliRunner().invoke(
        cli, ["mcp", "role", "create", "support", "--deny", "orders"]
    )
    assert result.exit_code == 2
    assert "No such option" in result.output
    assert "--deny" in result.output


def test_config_key_redact_and_mode_flag_are_refused(tmp_path: Path) -> None:
    redact = _invoke_mcp(
        "--connection-string",
        server_dsn(),
        "--config",
        _write_config(tmp_path, "[policy]\nredact = ['email']\n"),
    )
    assert redact.exit_code != 0
    assert "redact" in redact.output
    flag = _invoke_mcp("--connection-string", server_dsn(), "--mode", "full")
    assert flag.exit_code != 0
    assert "--mode" in flag.output
    assert "No such option" in flag.output


async def test_a_flood_of_unknown_tokens_gets_429() -> None:
    def _unreachable(principal: Any) -> Any:
        raise AssertionError(f"unexpected principal {principal!r}")

    async with scratch_database("mcp_flood_contract") as db:
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        router = PrincipalRouter(
            accounts, _unreachable, max_failed_per_source=3
        )
        statuses: list[int] = []
        retry: bytes | None = None
        for number in range(6):
            sent: list[dict[str, Any]] = []

            async def _receive() -> dict[str, Any]:
                await asyncio.sleep(0)
                return {
                    "type": "http.request",
                    "body": b"",
                    "more_body": False,
                }

            async def _send(
                message: dict[str, Any], bucket: list[dict[str, Any]] = sent
            ) -> None:
                await asyncio.sleep(0)
                bucket.append(message)

            scope: dict[str, Any] = {
                "type": "http",
                "method": "POST",
                "path": "/mcp",
                "headers": [
                    (b"host", b"example.invalid"),
                    (
                        b"authorization",
                        f"Bearer bmcp_guess-{number}".encode(),
                    ),
                ],
                "client": ("203.0.113.9", 5000),
            }
            await router(scope, _receive, _send)
            start = next(m for m in sent if m["type"] == "http.response.start")
            statuses.append(start["status"])
            if start["status"] == 429:
                retry = dict(start["headers"]).get(b"retry-after")
        assert statuses[:3] == [401, 401, 401]
        assert statuses[-1] == 429
        assert retry
