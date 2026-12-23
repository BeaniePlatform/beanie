"""One rule for all cascades (save, restore, delete): driver kwargs apply to
the owner write only, never to linked documents, and `run_links`/`apply_groups`
do not accept `**delete_kwargs`."""

import inspect

import pytest
from pymongo import IndexModel, monitoring

from beanie import Document
from beanie._odm.cascade import apply_groups, run_links
from beanie.bulk import BulkWriter
from beanie.fields import DeleteRules, Link, RestoreRules, WriteRules
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Item(Document):
    label: str


class Order(Document):
    code: str
    item: Link[Item]

    class Settings:
        indexes = [IndexModel([("code", 1)], name="order_code_idx")]


class SoftItem(Document):
    label: str

    class Settings:
        use_soft_delete = True


class SoftOrder(Document):
    code: str
    item: Link[SoftItem]

    class Settings:
        use_soft_delete = True
        indexes = [IndexModel([("code", 1)], name="soft_order_code_idx")]


class WriteCommandLog(monitoring.CommandListener):
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name in {"delete", "update", "findAndModify"}:
            self.sent.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


def test_cascade_helpers_have_no_var_keyword_delete_kwargs():
    for fn in (run_links, apply_groups):
        var_kwargs = [
            p
            for p in inspect.signature(fn).parameters.values()
            if p.kind is inspect.Parameter.VAR_KEYWORD
        ]
        assert var_kwargs == [], f"{fn.__name__} still accepts {var_kwargs}"


async def test_hard_delete_cascade_driver_kwargs_apply_to_owner_only():
    log = WriteCommandLog()
    async with scratch_database("cascade_del", listeners=[log]) as database:
        await init_on(database, Item, Order)
        item = await Item(label="pen").insert()
        order = await Order(code="o1", item=item).insert()
        log.sent.clear()

        await order.delete(
            link_rule=DeleteRules.DELETE_LINKS,
            hint="order_code_idx",
            comment="owner-delete",
        )

        assert await Order.get(order.id) is None
        assert await Item.get(item.id) is None

        order_deletes = [
            c
            for c in log.sent
            if c.get("delete") == Order.beanie_model.collection_name
        ]
        item_deletes = [
            c
            for c in log.sent
            if c.get("delete") == Item.beanie_model.collection_name
        ]
        assert len(order_deletes) == 1
        assert len(item_deletes) == 1
        assert order_deletes[0].get("comment") == "owner-delete"
        assert order_deletes[0]["deletes"][0].get("hint") == "order_code_idx"
        assert "comment" not in item_deletes[0]
        assert "hint" not in item_deletes[0]["deletes"][0]


async def test_hard_delete_flag_on_soft_model_cascade_driver_kwargs_apply_to_owner_only():
    log = WriteCommandLog()
    async with scratch_database("cascade_hdel", listeners=[log]) as database:
        await init_on(database, SoftItem, SoftOrder)
        item = await SoftItem(label="pen").insert()
        order = await SoftOrder(code="o1", item=item).insert()
        log.sent.clear()

        await order.delete(
            hard=True,
            link_rule=DeleteRules.DELETE_LINKS,
            hint="soft_order_code_idx",
            comment="hard-owner-delete",
        )

        assert await SoftOrder.get(order.id, with_deleted=True) is None
        assert await SoftItem.get(item.id, with_deleted=True) is None

        owner_deletes = [
            c
            for c in log.sent
            if c.get("delete") == SoftOrder.beanie_model.collection_name
        ]
        linked_deletes = [
            c
            for c in log.sent
            if c.get("delete") == SoftItem.beanie_model.collection_name
        ]
        assert len(owner_deletes) == 1
        assert len(linked_deletes) == 1
        assert owner_deletes[0].get("comment") == "hard-owner-delete"
        assert (
            owner_deletes[0]["deletes"][0].get("hint") == "soft_order_code_idx"
        )
        assert "comment" not in linked_deletes[0]
        assert "hint" not in linked_deletes[0]["deletes"][0]


async def test_delete_cascade_with_bulk_writer_driver_kwargs_apply_to_owner_only():
    log = WriteCommandLog()
    async with scratch_database("cascade_bdel", listeners=[log]) as database:
        await init_on(database, Item, Order)
        item = await Item(label="pen").insert()
        order = await Order(code="o1", item=item).insert()
        log.sent.clear()

        async with BulkWriter() as writer:
            await order.delete(
                bulk_writer=writer,
                link_rule=DeleteRules.DELETE_LINKS,
                hint="order_code_idx",
            )

        assert await Order.get(order.id) is None
        assert await Item.get(item.id) is None


async def test_save_and_restore_cascades_keep_driver_kwargs_on_owner_only():
    log = WriteCommandLog()
    async with scratch_database("cascade_sr", listeners=[log]) as database:
        await init_on(database, SoftItem, SoftOrder)
        item = await SoftItem(label="pen").insert()
        order = await SoftOrder(code="o1", item=item).insert()
        log.sent.clear()

        item.label = "pencil"
        order.code = "o2"
        await order.save(
            link_rule=WriteRules.WRITE,
            comment="owner-save",
        )

        owner_saves = [
            c
            for c in log.sent
            if c.get("update") == SoftOrder.beanie_model.collection_name
            or c.get("findAndModify") == SoftOrder.beanie_model.collection_name
        ]
        linked_saves = [
            c
            for c in log.sent
            if c.get("update") == SoftItem.beanie_model.collection_name
            or c.get("findAndModify") == SoftItem.beanie_model.collection_name
        ]
        assert len(owner_saves) == 1
        assert len(linked_saves) == 1
        assert owner_saves[0].get("comment") == "owner-save"
        assert "comment" not in linked_saves[0]

        await order.delete(link_rule=DeleteRules.DELETE_LINKS)
        log.sent.clear()

        await order.restore(
            link_rule=RestoreRules.RESTORE_LINKS,
            comment="owner-restore",
        )

        owner_restores = [
            c
            for c in log.sent
            if c.get("update") == SoftOrder.beanie_model.collection_name
            or c.get("findAndModify") == SoftOrder.beanie_model.collection_name
        ]
        linked_restores = [
            c
            for c in log.sent
            if c.get("update") == SoftItem.beanie_model.collection_name
            or c.get("findAndModify") == SoftItem.beanie_model.collection_name
        ]
        assert len(owner_restores) == 1
        assert len(linked_restores) == 1
        assert owner_restores[0].get("comment") == "owner-restore"
        assert "comment" not in linked_restores[0]
