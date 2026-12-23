"""Every Document write method that runs hooks accepts keyword-only
`on_hook_error` and forwards it to both `Before` and `After` hooks
(including `ValidateOnSave`, `update(..., upsert=True)`, `BulkWriter`
queued writes, and linked-document cascades).

Before-hook errors abort without persisting changes to MongoDB; after-hook
errors run after the write has persisted. A non-callable `on_hook_error` is
refused with `QueryError` and an explicit hint before any hook runs, before
any operation is queued on a `BulkWriter`, and even when hooks are skipped
or the write is a no-op.
"""

from datetime import datetime
from typing import Any

import pytest

from beanie import Document
from beanie.actions import (
    After,
    Before,
    Delete,
    Insert,
    Replace,
    Restore,
    Save,
    SaveChanges,
    SkipActionsOn,
    Update,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import HookError, QueryError
from beanie.fields import DeleteRules, Link, RestoreRules, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract

FAIL_ON: set[str] = set()
LOG: list[str] = []

INVALID_HANDLER_HINT = (
    "Pass a callable taking an Exception and returning an exception, or None."
)


def _maybe_fail(tag: str) -> None:
    LOG.append(tag)
    if tag in FAIL_ON:
        raise RuntimeError(f"boom:{tag}")


class TrackedRecord(Document):
    label: str = "initial"
    counter: int = 0
    touched_at: datetime | None = None

    class Settings:
        use_state_management = True
        use_soft_delete = True

    @before_event(ValidateOnSave)
    def pre_validate(self) -> None:
        _maybe_fail("before:validate")

    @after_event(ValidateOnSave)
    def post_validate(self) -> None:
        _maybe_fail("after:validate")

    @before_event(Insert)
    def pre_insert(self) -> None:
        _maybe_fail("before:insert")

    @after_event(Insert)
    def post_insert(self) -> None:
        _maybe_fail("after:insert")

    @before_event(Replace)
    def pre_replace(self) -> None:
        _maybe_fail("before:replace")

    @after_event(Replace)
    def post_replace(self) -> None:
        _maybe_fail("after:replace")

    @before_event(Save)
    def pre_save(self) -> None:
        _maybe_fail("before:save")

    @after_event(Save)
    def post_save(self) -> None:
        _maybe_fail("after:save")

    @before_event(SaveChanges)
    def pre_save_changes(self) -> None:
        _maybe_fail("before:save_changes")

    @after_event(SaveChanges)
    def post_save_changes(self) -> None:
        _maybe_fail("after:save_changes")

    @before_event(Update)
    def pre_update(self) -> None:
        _maybe_fail("before:update")

    @after_event(Update)
    def post_update(self) -> None:
        _maybe_fail("after:update")

    @before_event(Delete)
    def pre_delete(self) -> None:
        _maybe_fail("before:delete")

    @after_event(Delete)
    def post_delete(self) -> None:
        _maybe_fail("after:delete")

    @before_event(Restore)
    def pre_restore(self) -> None:
        _maybe_fail("before:restore")

    @after_event(Restore)
    def post_restore(self) -> None:
        _maybe_fail("after:restore")


class LinkedChild(Document):
    caption: str

    class Settings:
        use_soft_delete = True

    @before_event(Insert)
    def pre_child_insert(self) -> None:
        _maybe_fail("child:before:insert")

    @after_event(Insert)
    def post_child_insert(self) -> None:
        _maybe_fail("child:after:insert")

    @before_event(Save)
    def pre_child_save(self) -> None:
        _maybe_fail("child:before:save")

    @after_event(Save)
    def post_child_save(self) -> None:
        _maybe_fail("child:after:save")

    @before_event(Replace)
    def pre_child_replace(self) -> None:
        _maybe_fail("child:before:replace")

    @after_event(Replace)
    def post_child_replace(self) -> None:
        _maybe_fail("child:after:replace")

    @before_event(Delete)
    def pre_child_delete(self) -> None:
        _maybe_fail("child:before:delete")

    @after_event(Delete)
    def post_child_delete(self) -> None:
        _maybe_fail("child:after:delete")

    @before_event(Restore)
    def pre_child_restore(self) -> None:
        _maybe_fail("child:before:restore")

    @after_event(Restore)
    def post_child_restore(self) -> None:
        _maybe_fail("child:after:restore")


class LinkedParent(Document):
    caption: str
    child: Link[LinkedChild]

    class Settings:
        use_soft_delete = True


class LinkedGroupParent(Document):
    caption: str
    children: list[Link[LinkedChild]]

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def ready():
    async with init(
        TrackedRecord, LinkedChild, LinkedParent, LinkedGroupParent
    ):
        FAIL_ON.clear()
        LOG.clear()
        yield
        FAIL_ON.clear()
        LOG.clear()


def _make_handler(seen: list[Exception]):
    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError(
            f"intercepted:{exc}",
            hint="Hook failed during write.",
        )

    return handler


def _assert_invalid_handler_error(error: QueryError, bad_handler: Any) -> None:
    assert (
        str(error)
        == f"on_hook_error must be callable or None, got {bad_handler!r}"
    )
    assert error.beanie_hint == INVALID_HANDLER_HINT
    assert error.beanie_code == "query"


# ------------------------------------------- direct write methods + DB state


@pytest.mark.parametrize("direction", [Before, After])
async def test_insert_create_insert_one_insert_many_forward_on_hook_error(
    ready, direction
):
    tag = "before:insert" if direction is Before else "after:insert"
    FAIL_ON.add(tag)

    for call_name in ("insert", "create", "insert_one", "insert_many"):
        seen: list[Exception] = []
        handler = _make_handler(seen)
        doc = TrackedRecord(label=call_name)

        if call_name == "insert":
            call = doc.insert(on_hook_error=handler)
        elif call_name == "create":
            call = doc.create(on_hook_error=handler)
        elif call_name == "insert_one":
            call = TrackedRecord.insert_one(doc, on_hook_error=handler)
        else:
            call = TrackedRecord.insert_many([doc], on_hook_error=handler)

        with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
            await call

        assert isinstance(err.value.__cause__, RuntimeError)
        assert str(err.value.__cause__) == f"boom:{tag}"
        assert seen == [err.value.__cause__]

        stored = await TrackedRecord.find(
            TrackedRecord.label == call_name
        ).to_list()
        if direction is Before:
            assert stored == []
        else:
            assert len(stored) == 1


@pytest.mark.parametrize("direction", [Before, After])
async def test_save_replace_save_changes_replace_many_forward_on_hook_error(
    ready, direction
):
    prefix = "before" if direction is Before else "after"

    # save
    doc = await TrackedRecord(label="for-save").insert()
    FAIL_ON.clear()
    FAIL_ON.add(f"{prefix}:save")
    seen: list[Exception] = []
    doc.label = "saved"
    with pytest.raises(
        HookError, match=f"intercepted:boom:{prefix}:save"
    ) as err:
        await doc.save(on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]
    stored = await TrackedRecord.get(doc.id)
    assert stored is not None
    assert stored.label == ("for-save" if direction is Before else "saved")

    # replace
    FAIL_ON.clear()
    doc2 = await TrackedRecord(label="for-replace").insert()
    FAIL_ON.add(f"{prefix}:replace")
    seen.clear()
    doc2.label = "replaced"
    with pytest.raises(
        HookError, match=f"intercepted:boom:{prefix}:replace"
    ) as err:
        await doc2.replace(on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]
    stored2 = await TrackedRecord.get(doc2.id)
    assert stored2 is not None
    assert stored2.label == (
        "for-replace" if direction is Before else "replaced"
    )

    # save_changes
    FAIL_ON.clear()
    doc3 = await TrackedRecord(label="for-save-changes").insert()
    FAIL_ON.add(f"{prefix}:save_changes")
    seen.clear()
    doc3.label = "changed"
    with pytest.raises(
        HookError, match=f"intercepted:boom:{prefix}:save_changes"
    ) as err:
        await doc3.save_changes(on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]
    stored3 = await TrackedRecord.get(doc3.id)
    assert stored3 is not None
    assert stored3.label == (
        "for-save-changes" if direction is Before else "changed"
    )

    # replace_many
    FAIL_ON.clear()
    doc4 = await TrackedRecord(label="for-replace-many").insert()
    FAIL_ON.add(f"{prefix}:replace")
    seen.clear()
    doc4.label = "replaced-many"
    with pytest.raises(
        HookError, match=f"intercepted:boom:{prefix}:replace"
    ) as err:
        await TrackedRecord.replace_many(
            [doc4], on_hook_error=_make_handler(seen)
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]
    stored4 = await TrackedRecord.get(doc4.id)
    assert stored4 is not None
    assert stored4.label == (
        "for-replace-many" if direction is Before else "replaced-many"
    )


@pytest.mark.parametrize("direction", [Before, After])
async def test_update_set_current_date_inc_forward_on_hook_error(
    ready, direction
):
    tag = "before:update" if direction is Before else "after:update"

    for method in ("update", "set", "current_date", "inc"):
        FAIL_ON.clear()
        doc = await TrackedRecord(label=method, counter=0).insert()
        FAIL_ON.add(tag)
        seen: list[Exception] = []
        handler = _make_handler(seen)

        if method == "update":
            call = doc.update(
                {"$set": {"label": "updated"}}, on_hook_error=handler
            )
        elif method == "set":
            call = doc.set(
                {TrackedRecord.label: "set-val"}, on_hook_error=handler
            )
        elif method == "current_date":
            call = doc.current_date(
                {TrackedRecord.touched_at: True}, on_hook_error=handler
            )
        else:
            call = doc.inc({TrackedRecord.counter: 1}, on_hook_error=handler)

        with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
            await call

        assert isinstance(err.value.__cause__, RuntimeError)
        assert str(err.value.__cause__) == f"boom:{tag}"
        assert seen == [err.value.__cause__]

        stored = await TrackedRecord.get(doc.id)
        assert stored is not None
        if method == "update":
            assert stored.label == (
                method if direction is Before else "updated"
            )
        elif method == "set":
            assert stored.label == (
                method if direction is Before else "set-val"
            )
        elif method == "current_date":
            if direction is Before:
                assert stored.touched_at is None
            else:
                assert stored.touched_at is not None
        else:
            assert stored.counter == (0 if direction is Before else 1)


@pytest.mark.parametrize("direction", [Before, After])
async def test_update_upsert_forwards_on_hook_error_to_insert_hooks(
    ready, direction
):
    tag = "before:insert" if direction is Before else "after:insert"
    FAIL_ON.add(tag)
    seen: list[Exception] = []
    doc = TrackedRecord(label="upserted")

    with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
        await doc.update(
            {"$set": {"counter": 5}},
            upsert=True,
            on_hook_error=_make_handler(seen),
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]
    stored = await TrackedRecord.find(
        TrackedRecord.label == "upserted"
    ).to_list()
    if direction is Before:
        assert stored == []
    else:
        assert len(stored) == 1


@pytest.mark.parametrize("direction", [Before, After])
async def test_delete_soft_hard_restore_and_validate_self_forward_on_hook_error(
    ready, direction
):
    prefix = "before" if direction is Before else "after"

    # soft delete
    FAIL_ON.clear()
    soft_doc = await TrackedRecord(label="soft-del").insert()
    FAIL_ON.add(f"{prefix}:delete")
    seen: list[Exception] = []
    with pytest.raises(
        HookError, match=f"intercepted:boom:{prefix}:delete"
    ) as err:
        await soft_doc.delete(on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]
    stored_soft = await TrackedRecord.get(soft_doc.id, with_deleted=True)
    assert stored_soft is not None
    assert stored_soft.is_deleted() is (direction is After)

    # hard delete
    FAIL_ON.clear()
    hard_doc = await TrackedRecord(label="hard-del").insert()
    FAIL_ON.add(f"{prefix}:delete")
    seen.clear()
    with pytest.raises(
        HookError, match=f"intercepted:boom:{prefix}:delete"
    ) as err:
        await hard_doc.delete(hard=True, on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]
    stored_hard = await TrackedRecord.get(hard_doc.id, with_deleted=True)
    if direction is Before:
        assert stored_hard is not None
    else:
        assert stored_hard is None

    # restore
    FAIL_ON.clear()
    restore_doc = await TrackedRecord(label="to-restore").insert()
    await restore_doc.delete()
    FAIL_ON.add(f"{prefix}:restore")
    seen.clear()
    with pytest.raises(
        HookError, match=f"intercepted:boom:{prefix}:restore"
    ) as err:
        await restore_doc.restore(on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]
    stored_restore = await TrackedRecord.get(restore_doc.id, with_deleted=True)
    assert stored_restore is not None
    assert stored_restore.is_deleted() is (direction is Before)

    # validate_self
    FAIL_ON.clear()
    val_doc = TrackedRecord(label="to-validate")
    FAIL_ON.add(f"{prefix}:validate")
    seen.clear()
    with pytest.raises(
        HookError, match=f"intercepted:boom:{prefix}:validate"
    ) as err:
        await val_doc.validate_self(on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]


# ---------------------------------------- ValidateOnSave during write methods


@pytest.mark.parametrize("direction", [Before, After])
async def test_validate_on_save_hooks_during_writes_forward_on_hook_error(
    ready, direction
):
    tag = "before:validate" if direction is Before else "after:validate"

    # insert_many (via validate_many)
    FAIL_ON.clear()
    FAIL_ON.add(tag)
    seen: list[Exception] = []
    with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
        await TrackedRecord.insert_many(
            [TrackedRecord(label="im-val")],
            on_hook_error=_make_handler(seen),
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # replace_many (via validate_many)
    FAIL_ON.clear()
    existing_rm = await TrackedRecord(label="rm-val").insert()
    FAIL_ON.add(tag)
    seen.clear()
    existing_rm.label = "rm-val-2"
    with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
        await TrackedRecord.replace_many(
            [existing_rm], on_hook_error=_make_handler(seen)
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # save
    FAIL_ON.clear()
    existing_save = await TrackedRecord(label="save-val").insert()
    FAIL_ON.add(tag)
    seen.clear()
    existing_save.label = "save-val-2"
    with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
        await existing_save.save(on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # replace
    FAIL_ON.clear()
    existing_rep = await TrackedRecord(label="rep-val").insert()
    FAIL_ON.add(tag)
    seen.clear()
    existing_rep.label = "rep-val-2"
    with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
        await existing_rep.replace(on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # save_changes
    FAIL_ON.clear()
    existing_sc = await TrackedRecord(label="sc-val").insert()
    FAIL_ON.add(tag)
    seen.clear()
    existing_sc.label = "sc-val-2"
    with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
        await existing_sc.save_changes(on_hook_error=_make_handler(seen))
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]


# ----------------------------------------- BulkWriter queued writes (all ops)


@pytest.mark.parametrize("direction", [Before, After])
async def test_bulk_writer_update_row_ops_forward_on_hook_error(
    ready, direction
):
    tag = "before:update" if direction is Before else "after:update"

    for method in ("update", "set", "inc", "current_date"):
        FAIL_ON.clear()
        doc = await TrackedRecord(label=f"bw-{method}").insert()
        FAIL_ON.add(tag)
        seen: list[Exception] = []
        handler = _make_handler(seen)

        async def run_queued(
            m: str = method, d: TrackedRecord = doc, h: Any = handler
        ) -> None:
            async with BulkWriter() as writer:
                if m == "update":
                    await d.update(
                        {"$set": {"label": "bw-updated"}},
                        bulk_writer=writer,
                        on_hook_error=h,
                    )
                elif m == "set":
                    await d.set(
                        {TrackedRecord.label: "bw-set"},
                        bulk_writer=writer,
                        on_hook_error=h,
                    )
                elif m == "inc":
                    await d.inc(
                        {TrackedRecord.counter: 1},
                        bulk_writer=writer,
                        on_hook_error=h,
                    )
                else:
                    await d.current_date(
                        {TrackedRecord.touched_at: True},
                        bulk_writer=writer,
                        on_hook_error=h,
                    )

        with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
            await run_queued()
        assert isinstance(err.value.__cause__, RuntimeError)
        assert seen == [err.value.__cause__]


@pytest.mark.parametrize("direction", [Before, After])
async def test_bulk_writer_document_writes_forward_on_hook_error(
    ready, direction
):
    prefix = "before" if direction is Before else "after"

    cases = [
        ("insert", f"{prefix}:insert"),
        ("insert_many", f"{prefix}:insert"),
        ("save", f"{prefix}:save"),
        ("replace", f"{prefix}:replace"),
        ("save_changes", f"{prefix}:save_changes"),
        ("replace_many", f"{prefix}:replace"),
        ("delete", f"{prefix}:delete"),
        ("restore", f"{prefix}:restore"),
    ]

    for op, tag in cases:
        FAIL_ON.clear()
        existing: TrackedRecord | None = None
        if op not in ("insert", "insert_many"):
            existing = await TrackedRecord(label=f"bw-{op}").insert()
            if op == "restore":
                await existing.delete()
        FAIL_ON.add(tag)
        seen: list[Exception] = []
        handler = _make_handler(seen)

        async def run_op(
            name: str = op,
            target: TrackedRecord | None = existing,
            h: Any = handler,
        ) -> None:
            async with BulkWriter() as writer:
                if name == "insert":
                    await TrackedRecord(label="bw-ins").insert(
                        bulk_writer=writer, on_hook_error=h
                    )
                elif name == "insert_many":
                    await TrackedRecord.insert_many(
                        [TrackedRecord(label="bw-im")],
                        bulk_writer=writer,
                        on_hook_error=h,
                    )
                elif name == "save":
                    assert target is not None
                    target.label = "bw-saved"
                    await target.save(bulk_writer=writer, on_hook_error=h)
                elif name == "replace":
                    assert target is not None
                    target.label = "bw-replaced"
                    await target.replace(bulk_writer=writer, on_hook_error=h)
                elif name == "save_changes":
                    assert target is not None
                    target.label = "bw-sc"
                    await target.save_changes(
                        bulk_writer=writer, on_hook_error=h
                    )
                elif name == "replace_many":
                    assert target is not None
                    target.label = "bw-rm"
                    await TrackedRecord.replace_many(
                        [target], bulk_writer=writer, on_hook_error=h
                    )
                elif name == "delete":
                    assert target is not None
                    await target.delete(bulk_writer=writer, on_hook_error=h)
                else:
                    assert target is not None
                    await target.restore(bulk_writer=writer, on_hook_error=h)

        with pytest.raises(HookError, match=f"intercepted:boom:{tag}") as err:
            await run_op()
        assert isinstance(err.value.__cause__, RuntimeError)
        assert seen == [err.value.__cause__]


# --------------------------------------------------------- cascade link ops


@pytest.mark.parametrize("direction", [Before, After])
async def test_cascade_links_forward_on_hook_error(ready, direction):
    prefix = "before" if direction is Before else "after"

    # insert(link_rule=WriteRules.WRITE)
    FAIL_ON.clear()
    FAIL_ON.add(f"child:{prefix}:insert")
    seen: list[Exception] = []
    parent = LinkedParent(caption="p-ins", child=LinkedChild(caption="c-ins"))
    with pytest.raises(
        HookError, match=f"intercepted:boom:child:{prefix}:insert"
    ) as err:
        await parent.insert(
            link_rule=WriteRules.WRITE, on_hook_error=_make_handler(seen)
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # insert_many(..., link_rule=WriteRules.WRITE)
    FAIL_ON.clear()
    FAIL_ON.add(f"child:{prefix}:insert")
    seen.clear()
    parent_im = LinkedParent(caption="p-im", child=LinkedChild(caption="c-im"))
    with pytest.raises(
        HookError, match=f"intercepted:boom:child:{prefix}:insert"
    ) as err:
        await LinkedParent.insert_many(
            [parent_im],
            link_rule=WriteRules.WRITE,
            on_hook_error=_make_handler(seen),
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # save(link_rule=WriteRules.WRITE)
    FAIL_ON.clear()
    parent_save = await LinkedParent(
        caption="p-save", child=LinkedChild(caption="c-save")
    ).insert(link_rule=WriteRules.WRITE)
    FAIL_ON.add(f"child:{prefix}:save")
    seen.clear()
    with pytest.raises(
        HookError, match=f"intercepted:boom:child:{prefix}:save"
    ) as err:
        await parent_save.save(
            link_rule=WriteRules.WRITE, on_hook_error=_make_handler(seen)
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # replace(link_rule=WriteRules.WRITE)
    FAIL_ON.clear()
    parent_rep = await LinkedParent(
        caption="p-rep", child=LinkedChild(caption="c-rep")
    ).insert(link_rule=WriteRules.WRITE)
    FAIL_ON.add(f"child:{prefix}:replace")
    seen.clear()
    with pytest.raises(
        HookError, match=f"intercepted:boom:child:{prefix}:replace"
    ) as err:
        await parent_rep.replace(
            link_rule=WriteRules.WRITE, on_hook_error=_make_handler(seen)
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # replace_many(..., link_rule=WriteRules.WRITE)
    FAIL_ON.clear()
    parent_rm = await LinkedParent(
        caption="p-rm", child=LinkedChild(caption="c-rm")
    ).insert(link_rule=WriteRules.WRITE)
    FAIL_ON.add(f"child:{prefix}:replace")
    seen.clear()
    with pytest.raises(
        HookError, match=f"intercepted:boom:child:{prefix}:replace"
    ) as err:
        await LinkedParent.replace_many(
            [parent_rm],
            link_rule=WriteRules.WRITE,
            on_hook_error=_make_handler(seen),
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # delete(link_rule=DeleteRules.DELETE_LINKS)
    FAIL_ON.clear()
    parent_del = await LinkedParent(
        caption="p-del", child=LinkedChild(caption="c-del")
    ).insert(link_rule=WriteRules.WRITE)
    FAIL_ON.add(f"child:{prefix}:delete")
    seen.clear()
    with pytest.raises(
        HookError, match=f"intercepted:boom:child:{prefix}:delete"
    ) as err:
        await parent_del.delete(
            link_rule=DeleteRules.DELETE_LINKS,
            on_hook_error=_make_handler(seen),
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]

    # restore(link_rule=RestoreRules.RESTORE_LINKS)
    FAIL_ON.clear()
    parent_res = await LinkedParent(
        caption="p-res", child=LinkedChild(caption="c-res")
    ).insert(link_rule=WriteRules.WRITE)
    await parent_res.delete(link_rule=DeleteRules.DELETE_LINKS)
    FAIL_ON.add(f"child:{prefix}:restore")
    seen.clear()
    with pytest.raises(
        HookError, match=f"intercepted:boom:child:{prefix}:restore"
    ) as err:
        await parent_res.restore(
            link_rule=RestoreRules.RESTORE_LINKS,
            on_hook_error=_make_handler(seen),
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]


@pytest.mark.parametrize("direction", [Before, After])
async def test_cascade_list_links_and_bulk_writer_forward_on_hook_error(
    ready, direction
):
    prefix = "before" if direction is Before else "after"

    # list of 2 links -> exercises _apply_together and after_sink
    FAIL_ON.clear()
    FAIL_ON.add(f"child:{prefix}:insert")
    seen: list[Exception] = []
    group_parent = LinkedGroupParent(
        caption="group",
        children=[LinkedChild(caption="first"), LinkedChild(caption="second")],
    )
    with pytest.raises(
        HookError, match=f"intercepted:boom:child:{prefix}:insert"
    ) as err:
        await group_parent.insert(
            link_rule=WriteRules.WRITE, on_hook_error=_make_handler(seen)
        )
    assert isinstance(err.value.__cause__, RuntimeError)
    if direction is Before:
        assert seen == [err.value.__cause__]
    else:
        # Both children in the list run their after-hooks in _apply_together
        assert len(seen) == 2
        assert seen[0] is err.value.__cause__

    # BulkWriter cascade -> exercises _queue_step
    FAIL_ON.clear()
    FAIL_ON.add(f"child:{prefix}:insert")
    seen.clear()
    bw_parent = LinkedParent(caption="bw-p", child=LinkedChild(caption="bw-c"))

    async def run_bw_cascade() -> None:
        async with BulkWriter() as writer:
            await bw_parent.insert(
                link_rule=WriteRules.WRITE,
                bulk_writer=writer,
                on_hook_error=_make_handler(seen),
            )

    with pytest.raises(
        HookError, match=f"intercepted:boom:child:{prefix}:insert"
    ) as err:
        await run_bw_cascade()
    assert isinstance(err.value.__cause__, RuntimeError)
    assert seen == [err.value.__cause__]


# ----------------------------------------- invalid on_hook_error refusal


@pytest.mark.parametrize("bad_handler", ["nope", 42, True])
async def test_invalid_on_hook_error_refused_everywhere_before_hooks_or_writes(
    ready, bad_handler
):
    # Direct insert, plus skip_actions_on=OWNER (must refuse even when skipped)
    with pytest.raises(QueryError) as caught:
        await TrackedRecord(label="bad").insert(on_hook_error=bad_handler)
    _assert_invalid_handler_error(caught.value, bad_handler)

    with pytest.raises(QueryError) as caught_skip:
        await TrackedRecord(label="bad-skip").insert(
            skip_actions_on=SkipActionsOn.OWNER, on_hook_error=bad_handler
        )
    _assert_invalid_handler_error(caught_skip.value, bad_handler)

    # BulkWriter queuing must refuse before queuing anything
    writer = BulkWriter()
    with pytest.raises(QueryError) as caught_bw:
        await TrackedRecord(label="bad-bw").insert(
            bulk_writer=writer, on_hook_error=bad_handler
        )
    _assert_invalid_handler_error(caught_bw.value, bad_handler)
    assert writer.operations == []

    assert LOG == []
    assert await TrackedRecord.count() == 0


async def test_invalid_on_hook_error_refused_on_all_methods_and_no_ops(ready):
    bad: Any = "not-a-callable"
    doc = await TrackedRecord(label="existing").insert()
    deleted_doc = await TrackedRecord(label="already-deleted").insert()
    await deleted_doc.delete()
    LOG.clear()

    # Every remaining write method + no-op writes
    calls = [
        lambda: TrackedRecord(label="c").create(on_hook_error=bad),
        lambda: TrackedRecord.insert_one(
            TrackedRecord(label="io"), on_hook_error=bad
        ),
        lambda: TrackedRecord.insert_many(
            [TrackedRecord(label="im")], on_hook_error=bad
        ),
        lambda: doc.save(on_hook_error=bad),
        lambda: doc.replace(on_hook_error=bad),
        # no-op save_changes (no diff)
        lambda: doc.save_changes(on_hook_error=bad),
        lambda: TrackedRecord.replace_many([doc], on_hook_error=bad),
        lambda: doc.update({"$set": {"label": "x"}}, on_hook_error=bad),
        lambda: doc.set({TrackedRecord.label: "x"}, on_hook_error=bad),
        lambda: doc.inc({TrackedRecord.counter: 1}, on_hook_error=bad),
        lambda: doc.current_date(
            {TrackedRecord.touched_at: True}, on_hook_error=bad
        ),
        lambda: doc.delete(on_hook_error=bad),
        # no-op delete (already soft-deleted)
        lambda: deleted_doc.delete(on_hook_error=bad),
        lambda: deleted_doc.restore(on_hook_error=bad),
        # no-op restore (not deleted)
        lambda: doc.restore(on_hook_error=bad),
        lambda: doc.validate_self(on_hook_error=bad),
    ]

    for make_call in calls:
        with pytest.raises(QueryError) as caught:
            await make_call()
        _assert_invalid_handler_error(caught.value, bad)

    assert LOG == []
