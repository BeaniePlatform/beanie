"""Feature tests verifying that View models are read-only in DataService, Admin, and MCP."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document, View
from beanie._modes import Mode, Way
from beanie._rights import WRITE_RIGHTS, Right
from beanie._rights_patterns import Name
from beanie.exceptions import PolicyError, ViewNotInitializedError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from beanie.platform.admin import ActionContext, AdminConfig, ModelAdmin
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._models import ModelCatalog
from beanie.platform.admin._security import csrf_token
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.admin import KEY, AdminClient
from tests.support.database import init_on
from tests.support.mcp import assert_refused

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
HTMX_TOKEN = {**TOKEN, "HX-Request": "true"}
READ_ONLY_RIGHTS = frozenset(
    {Right.READ, Right.QUERY, Right.EXPORT, Right.HISTORY}
)


class CatalogItem(Document):
    name: str
    price: int = 0
    category: str = "general"

    class Settings:
        name = "catalog_items"


class PremiumItemView(View):
    name: str
    price: int

    class Settings:
        name = "premium_items_view"
        source = CatalogItem
        pipeline: ClassVar[list[dict[str, Any]]] = [
            {"$match": {"price": {"$gte": 100}}},
            {"$project": {"name": 1, "price": 1}},
        ]


class UninitializedItemView(View):
    name: str

    class Settings:
        name = "uninitialized_items_view"
        source = CatalogItem
        pipeline: ClassVar[list[dict[str, Any]]] = []


MODELS: tuple[Any, ...] = (CatalogItem, PremiumItemView)
MODEL_MAP: dict[str, Any] = {
    "catalog_items": CatalogItem,
    "premium_items_view": PremiumItemView,
}


async def mark_item(context: ActionContext) -> None:
    await context.model.find({"_id": {"$in": context.ids}}).count()


class CatalogItemAdmin(ModelAdmin):
    actions = [mark_item]


class PremiumItemViewAdmin(ModelAdmin):
    actions = [mark_item]


REGISTRY: dict[Any, type[ModelAdmin]] = {
    CatalogItem: CatalogItemAdmin,
    PremiumItemView: PremiumItemViewAdmin,
}


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[Any, ...]:
    await init_on(scratch_db, CatalogItem, PremiumItemView, skip_indexes=True)
    await CatalogItem.insert_many(
        [
            CatalogItem(name="Tin", price=10, category="basic"),
            CatalogItem(name="Silver", price=150, category="premium"),
            CatalogItem(name="Gold", price=500, category="premium"),
        ]
    )
    return MODELS


async def _full_client(
    make_client: Callable[..., Any],
    *,
    registry: dict[Any, type[ModelAdmin]] | None = None,
) -> AdminClient:
    options: dict[str, Any] = {"config": AdminConfig(key=KEY, mode=Mode.FULL)}
    if registry is not None:
        options["registry"] = registry
    return await make_client(**options)


def _service(
    scratch_db: AsyncDatabase[Any], policy: Policy | None = None
) -> DataService:
    return DataService(
        scratch_db,
        policy or Policy(mode=Mode.FULL),
        models=MODEL_MAP,
    )


async def test_data_service_drops_write_rights_for_view_in_usable_and_rights(
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[Any, ...],
) -> None:
    assert admin_models == MODELS
    service = _service(scratch_db)

    infos = {info.name: info for info in await service.collections()}
    assert set(infos) == {"catalog_items", "premium_items_view"}

    # Unmodeled collections have no rights and raise PolicyError in require_right.
    assert service.rights("unmodeled_collection") == frozenset()
    with pytest.raises(PolicyError, match="has no model"):
        service.require_right("unmodeled_collection", Right.READ)

    # Regular Document keeps full write rights under Mode.FULL.
    assert set(WRITE_RIGHTS).issubset(infos["catalog_items"].rights)
    assert set(WRITE_RIGHTS).issubset(service.rights("catalog_items"))

    # View keeps read-side rights only; write rights are stripped in shared _usable/rights.
    view_info = infos["premium_items_view"]
    assert view_info.rights == READ_ONLY_RIGHTS
    assert view_info.rights.isdisjoint(WRITE_RIGHTS)
    assert service.rights("premium_items_view") == READ_ONLY_RIGHTS

    # require_right allows every read-side right and refuses every write right with PolicyError + hint.
    for read_right in READ_ONLY_RIGHTS:
        service.require_right("premium_items_view", read_right)
    for write_right in WRITE_RIGHTS:
        with pytest.raises(PolicyError, match="read only") as raised:
            service.require_right("premium_items_view", write_right)
        assert raised.value.beanie_hint
        assert "source collection" in raised.value.beanie_hint

    # Narrow role with only Right.READ preserves only Right.READ (never widens to all read rights).
    reader_role = AccessRole(
        name="view-reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("premium_items_view"),),
        rights=frozenset({Right.READ}),
    )
    reader_service = _service(
        scratch_db,
        Policy(mode=Mode.FULL, person=effective([reader_role])),
    )
    reader_infos = {
        info.name: info for info in await reader_service.collections()
    }
    assert set(reader_infos) == {"premium_items_view"}
    assert reader_infos["premium_items_view"].rights == frozenset({Right.READ})
    assert reader_service.rights("premium_items_view") == frozenset(
        {Right.READ}
    )

    # Role with only a write right (no Right.READ) yields empty rights and omits the View.
    writer_only_role = AccessRole(
        name="view-writer-only",
        mode=Mode.FULL,
        collections=Collections.SELECTED,
        select=(Name("premium_items_view"),),
        rights=frozenset({Right.CREATE}),
    )
    writer_only_service = _service(
        scratch_db,
        Policy(mode=Mode.FULL, person=effective([writer_only_role])),
    )
    assert writer_only_service.rights("premium_items_view") == frozenset()
    assert await writer_only_service.collections() == []
    assert await writer_only_service.collection_names() == []

    # Denied collection omits the View even under Mode.FULL.
    denied_service = _service(
        scratch_db,
        Policy(
            mode=Mode.FULL,
            collections_deny=(Name("premium_items_view"),),
        ),
    )
    assert denied_service.rights("premium_items_view") == frozenset()
    assert await denied_service.collection_names() == ["catalog_items"]

    # per_collection_mode still strips write rights on the View.
    scoped_service = _service(
        scratch_db,
        Policy(
            mode=Mode.FULL,
            per_collection_mode=(
                (Name("premium_items_view"), Mode.NO_DELETE),
            ),
        ),
    )
    assert scoped_service.rights("premium_items_view") == READ_ONLY_RIGHTS


async def test_data_service_writes_on_view_raise_policy_error_with_hint_and_reads_work(
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[Any, ...],
) -> None:
    assert admin_models == MODELS
    service = _service(scratch_db)
    assert service.rights("premium_items_view") == READ_ONLY_RIGHTS

    # Reads work normally on the View.
    assert service.declared("premium_items_view").kind == "view"
    page = await service.find("premium_items_view", {})
    assert sorted(doc["name"] for doc in page.documents) == ["Gold", "Silver"]
    assert await service.count("premium_items_view", {}) == 2
    agg = await service.aggregate(
        "premium_items_view",
        [{"$match": {"price": {"$gte": 500}}}],
    )
    assert [doc["name"] for doc in agg.documents] == ["Gold"]

    # Every write method (both real and dry_run, both Way.QUERY and Way.OBJECT) raises PolicyError + hint.
    for dry_run in (False, True):
        with pytest.raises(PolicyError, match="read only") as ins_err:
            await service.insert(
                "premium_items_view",
                [{"name": "Platinum", "price": 900}],
                dry_run=dry_run,
            )
        assert ins_err.value.beanie_hint
        assert "source collection" in ins_err.value.beanie_hint

        with pytest.raises(PolicyError, match="read only") as chg_err:
            await service.change(
                "premium_items_view",
                {"name": "Gold"},
                {"name": "Brass"},
                dry_run=dry_run,
            )
        assert chg_err.value.beanie_hint
        assert "source collection" in chg_err.value.beanie_hint

        with pytest.raises(PolicyError, match="read only") as upd_err:
            await service.update(
                "premium_items_view",
                {"name": "Gold"},
                {"$set": {"name": "Brass"}},
                dry_run=dry_run,
            )
        assert upd_err.value.beanie_hint
        assert "source collection" in upd_err.value.beanie_hint

        for way in (Way.QUERY, Way.OBJECT):
            with pytest.raises(PolicyError, match="read only") as del_err:
                await service.delete(
                    "premium_items_view",
                    {"name": "Gold"},
                    way=way,
                    dry_run=dry_run,
                )
            assert del_err.value.beanie_hint
            assert "source collection" in del_err.value.beanie_hint

            with pytest.raises(PolicyError, match="read only") as rst_err:
                await service.restore(
                    "premium_items_view",
                    {"name": "Gold"},
                    way=way,
                    dry_run=dry_run,
                )
            assert rst_err.value.beanie_hint
            assert "source collection" in rst_err.value.beanie_hint

    assert await scratch_db["catalog_items"].count_documents({}) == 3
    gold = await scratch_db["catalog_items"].find_one({"name": "Gold"})
    assert gold is not None
    assert gold["price"] == 500


async def test_admin_view_pages_hide_all_write_controls_while_document_pages_show_them(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[Any, ...],
) -> None:
    assert admin_models == MODELS
    client = await _full_client(make_client, registry=REGISTRY)

    # Sanity check: the Document collection shows write controls and actions in Mode.FULL.
    doc_list = await client.get("/c/catalog_items?f=name|is|Gold")
    assert doc_list.status_code == 200
    assert "New document" in doc_list.text
    assert "Delete selected" in doc_list.text
    assert "Delete what matches" in doc_list.text
    assert "Duplicate" in doc_list.text
    assert 'data-inline="' in doc_list.text
    assert "mark_item" in doc_list.text

    # View collection pages (list, table, json, filtered) render rows but hide every write control & action.
    for path in (
        "/c/premium_items_view",
        "/c/premium_items_view?view=table",
        "/c/premium_items_view?view=json",
        "/c/premium_items_view?f=name|is|Gold",
        '/c/premium_items_view?raw={"name":"Gold"}',
    ):
        view_page = await client.get(path)
        assert view_page.status_code == 200, path
        assert "Gold" in view_page.text, path
        assert "Tin" not in view_page.text, path
        assert "New document" not in view_page.text, path
        assert "Delete selected" not in view_page.text, path
        assert "Delete what matches" not in view_page.text, path
        assert "Duplicate" not in view_page.text, path
        assert "/delete" not in view_page.text, path
        assert 'data-inline="' not in view_page.text, path
        assert "mark_item" not in view_page.text, path

    # View document detail page renders the row but hides Duplicate, Delete, and inline edit.
    gold = await scratch_db["catalog_items"].find_one({"name": "Gold"})
    assert gold is not None
    doc_id = str(gold["_id"])
    view_doc = await client.get(f"/c/premium_items_view/d/{doc_id}")
    assert view_doc.status_code == 200
    assert "Gold" in view_doc.text
    assert "Duplicate" not in view_doc.text
    assert f"/c/premium_items_view/d/{doc_id}/delete" not in view_doc.text
    assert 'data-inline="' not in view_doc.text


async def test_admin_direct_write_routes_on_view_are_refused_with_403(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[Any, ...],
) -> None:
    assert admin_models == MODELS
    client = await _full_client(make_client, registry=REGISTRY)
    gold = await scratch_db["catalog_items"].find_one({"name": "Gold"})
    assert gold is not None
    doc_id = str(gold["_id"])

    # Direct GET/POST to create, inline edit, single delete, restore, bulk delete, and actions are all 403
    # and include both the read-only explanation and the source-collection hint.
    responses = [
        ("GET /new", await client.get("/c/premium_items_view/new")),
        (
            "POST /new/save",
            await client.post(
                "/c/premium_items_view/new/save",
                data={"document": '{"name": "Platinum", "price": 900}'},
                headers=TOKEN,
            ),
        ),
        (
            "POST /inline",
            await client.post(
                "/c/premium_items_view/inline",
                json={
                    "documents": [
                        {
                            "id": doc_id,
                            "fields": {
                                "name": {"was": "Gold", "value": "Brass"}
                            },
                        }
                    ]
                },
                headers=TOKEN,
            ),
        ),
        (
            "GET /d/id/delete",
            await client.get(f"/c/premium_items_view/d/{doc_id}/delete"),
        ),
        (
            "POST /d/id/delete",
            await client.post(
                f"/c/premium_items_view/d/{doc_id}/delete",
                headers=TOKEN,
            ),
        ),
        (
            "POST /d/id/restore",
            await client.post(
                f"/c/premium_items_view/d/{doc_id}/restore",
                headers=TOKEN,
            ),
        ),
        (
            "HTMX POST /d/id/restore",
            await client.post(
                f"/c/premium_items_view/d/{doc_id}/restore",
                headers=HTMX_TOKEN,
            ),
        ),
        ("GET /delete", await client.get("/c/premium_items_view/delete")),
        (
            "POST /delete",
            await client.post(
                "/c/premium_items_view/delete",
                data={"confirm": "delete"},
                headers=TOKEN,
            ),
        ),
        (
            "POST /action",
            await client.post(
                "/c/premium_items_view/action",
                data={"action": "mark_item", "id": [doc_id]},
                headers=TOKEN,
            ),
        ),
        (
            "POST /action/run",
            await client.post(
                "/c/premium_items_view/action/run",
                data={"action": "mark_item", "id": [doc_id]},
                headers=TOKEN,
            ),
        ),
    ]
    for label, response in responses:
        assert response.status_code == 403, (label, response.status_code)
        combined = response.text + " " + response.headers.get("HX-Trigger", "")
        assert "read only" in combined, (label, combined[:300])
        assert "source collection" in combined, (label, combined[:300])

    # Source collection is untouched.
    assert await scratch_db["catalog_items"].count_documents({}) == 3
    still_gold = await scratch_db["catalog_items"].find_one(
        {"_id": gold["_id"]}
    )
    assert still_gold is not None
    assert still_gold["name"] == "Gold"


async def test_mcp_describe_and_write_tools_enforce_view_read_only_while_reads_work(
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[Any, ...],
) -> None:
    assert admin_models == MODELS
    service = _service(scratch_db)
    box = Toolbox(service, store=QueryStore(), models=MODEL_MAP)

    # describe(database) and describe(collection) report no write rights for the View.
    db_info = await box.call("describe", {"topic": "database"})
    assert db_info["ok"] is True
    by_name = {entry["name"]: entry for entry in db_info["collections"]}
    assert "insert" in by_name["catalog_items"]["can"]
    assert "update" in by_name["catalog_items"]["can"]
    assert "delete" in by_name["catalog_items"]["can"]
    assert set(by_name["premium_items_view"]["can"]) == {
        r.value for r in READ_ONLY_RIGHTS
    }

    col_info = await box.call(
        "describe", {"topic": "collection", "collection": "premium_items_view"}
    )
    assert col_info["ok"] is True
    assert set(col_info["can"]) == {r.value for r in READ_ONLY_RIGHTS}

    doc_col_info = await box.call(
        "describe", {"topic": "collection", "collection": "catalog_items"}
    )
    assert doc_col_info["ok"] is True
    assert "insert" in doc_col_info["can"]

    # Read tools (query / aggregate / count) work normally on both the View and its source Document.
    found_doc = await box.call(
        "query",
        {
            "collection": "catalog_items",
            "pipeline": [{"$match": {"name": "Gold"}}],
        },
    )
    assert found_doc["ok"] is True
    assert [row["name"] for row in found_doc["documents"]] == ["Gold"]

    found = await box.call(
        "query",
        {
            "collection": "premium_items_view",
            "pipeline": [{"$match": {"name": "Gold"}}],
        },
    )
    assert found["ok"] is True
    assert [row["name"] for row in found["documents"]] == ["Gold"]

    counted = await box.call(
        "query",
        {
            "collection": "premium_items_view",
            "pipeline": [{"$count": "total"}],
        },
    )
    assert counted["ok"] is True
    assert counted["documents"] == [{"total": 2}]

    # Write tools (insert, change, update, delete, restore; query & object; dry_run False & True) refuse cleanly.
    writes: tuple[dict[str, Any], ...] = (
        {
            "way": "object",
            "step": "insert",
            "collection": "premium_items_view",
            "documents": [{"name": "Platinum", "price": 900}],
        },
        {
            "way": "object",
            "step": "change",
            "collection": "premium_items_view",
            "filter": {"name": "Gold"},
            "set": {"name": "Brass"},
            "expected_count": 1,
        },
        {
            "way": "query",
            "step": "update",
            "collection": "premium_items_view",
            "filter": {"name": "Gold"},
            "update": {"$set": {"name": "Brass"}},
            "expected_count": 1,
        },
        {
            "way": "query",
            "step": "delete",
            "collection": "premium_items_view",
            "filter": {"name": "Gold"},
            "expected_count": 1,
        },
        {
            "way": "object",
            "step": "delete",
            "collection": "premium_items_view",
            "filter": {"name": "Gold"},
            "expected_count": 1,
        },
        {
            "way": "query",
            "step": "restore",
            "collection": "premium_items_view",
            "filter": {"name": "Gold"},
            "expected_count": 1,
        },
        {
            "way": "object",
            "step": "restore",
            "collection": "premium_items_view",
            "filter": {"name": "Gold"},
            "expected_count": 1,
        },
    )
    for dry_run in (False, True):
        for payload in writes:
            answer = await box.call("change", {**payload, "dry_run": dry_run})
            assert_refused(answer, "PremiumItemView is a view", "read only")
            assert "source collection" in answer["hint"]

    assert await scratch_db["catalog_items"].count_documents({}) == 3


async def test_uninitialized_view_raises_and_handles_view_not_initialized_error(
    scratch_db: AsyncDatabase[Any],
) -> None:
    with pytest.raises(ViewNotInitializedError) as raised:
        UninitializedItemView.get_pymongo_collection()
    assert raised.value.beanie_hint
    assert "init_beanie" in raised.value.beanie_hint

    uninitialized: list[Any] = [UninitializedItemView]
    catalog = ModelCatalog.build(uninitialized)
    view = catalog.view("uninitialized_items_view")
    assert view is not None
    problems = view.problems({"name": "Gold"})
    assert len(problems) == 1
    assert "init_beanie" in problems[0]

    state = AdminState(AdminConfig(key=KEY), None, None, scratch_db)
    state.models = catalog
    assert await state._connect() is False
    assert state.error is not None
    assert "UninitializedItemView is not initialized" in state.error
    assert "init_beanie" in state.error
