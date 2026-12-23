"""`on_hook_error` intercepts exceptions raised by user-registered hooks
without catching errors raised by the ODM operation itself.

Covers `ActionRegistry.run_actions` directly, sync and async hooks in both
`Before` and `After` directions, parallel async hook groups,
`@before_field_change`, hooks raising `ValidationError`, `BeanieError`,
`PyMongoError`, and custom `RuntimeError`, default `on_hook_error=None`,
and non-hook errors (document validation, duplicate key, revision conflict,
missing document).
"""

from typing import Annotated, Any

import pytest
from bson import ObjectId
from pydantic import BaseModel, PrivateAttr, ValidationError
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie import Document
from beanie._odm.actions import ActionRegistry
from beanie.actions import (
    After,
    Before,
    Insert,
    ValidateOnSave,
    after_event,
    before_event,
    before_field_change,
)
from beanie.exceptions import (
    DocumentNotFoundError,
    HookError,
    QueryError,
    RevisionConflictError,
    StateError,
)
from beanie.fields import Indexed
from tests.support.database import init

pytestmark = pytest.mark.feature


class _PayloadCheck(BaseModel):
    quantity: int


def _make_validation_error() -> ValidationError:
    try:
        _PayloadCheck.model_validate({"quantity": "not-an-int"})
    except ValidationError as error:
        return error
    raise AssertionError("expected ValidationError")


class SyncBeforeFailure(Document):
    title: str
    error_kind: str = "runtime"

    @before_event(Insert)
    def reject_insert(self) -> None:
        if self.error_kind == "validation":
            raise _make_validation_error()
        if self.error_kind == "beanie":
            raise StateError(
                "hook state refusal",
                hint="Fix the state before inserting.",
            )
        if self.error_kind == "pymongo":
            raise PyMongoError("driver error inside hook")
        if self.error_kind == "runtime":
            raise RuntimeError("custom hook runtime failure")


class SyncAfterFailure(Document):
    title: str

    @after_event(Insert)
    def fail_after_insert(self) -> None:
        raise RuntimeError("sync after hook failed")


class AsyncBeforeFailure(Document):
    title: str
    error_kind: str = "runtime"

    @before_event(Insert)
    async def reject_insert_async(self) -> None:
        if self.error_kind == "validation":
            raise _make_validation_error()
        if self.error_kind == "beanie":
            raise StateError(
                "async hook state refusal",
                hint="Fix the state before inserting.",
            )
        if self.error_kind == "pymongo":
            raise PyMongoError("async driver error inside hook")
        if self.error_kind == "runtime":
            raise RuntimeError("async before hook failed")


class AsyncAfterFailure(Document):
    title: str

    @after_event(Insert)
    async def fail_after_insert_async(self) -> None:
        raise RuntimeError("async after hook failed")


class ParallelSingleHook(Document):
    title: str

    @before_event(Insert, parallel=True)
    async def single_parallel_fail(self) -> None:
        raise RuntimeError("single parallel hook failed")


class ParallelGroupHooks(Document):
    title: str

    @before_event(Insert, parallel=True)
    async def first_parallel(self) -> None:
        return None

    @before_event(Insert, parallel=True)
    async def second_parallel_fail(self) -> None:
        raise RuntimeError("grouped parallel hook failed")


class WatchedFieldDoc(Document):
    title: str
    status: str = "draft"

    class Settings:
        use_state_management = True

    @before_field_change("status")
    def reject_status_change(self) -> None:
        if self.status == "forbidden":
            raise RuntimeError("status transition rejected")


class ValidatedOrder(Document):
    sku: Annotated[str, Indexed(unique=True)]
    amount: int
    _trace: list[str] = PrivateAttr(default_factory=list)

    class Settings:
        validate_on_save = True
        use_revision = True

    @before_event(ValidateOnSave)
    def note_validate(self) -> None:
        self._trace.append("before_validate")


class ValidateHookFailure(Document):
    sku: str

    class Settings:
        validate_on_save = True

    @before_event(ValidateOnSave)
    def fail_during_validate_hook(self) -> None:
        raise _make_validation_error()


class DirectActionDoc(Document):
    title: str
    _called: list[str] = PrivateAttr(default_factory=list)

    @before_event(Insert)
    def sync_before(self) -> None:
        self._called.append("sync_before")
        raise RuntimeError("direct sync hook failure")

    @after_event(Insert)
    async def async_after(self) -> None:
        self._called.append("async_after")
        raise RuntimeError("direct async hook failure")


@pytest.fixture
async def ready():
    async with init(
        SyncBeforeFailure,
        SyncAfterFailure,
        AsyncBeforeFailure,
        AsyncAfterFailure,
        ParallelSingleHook,
        ParallelGroupHooks,
        WatchedFieldDoc,
        ValidatedOrder,
        ValidateHookFailure,
        DirectActionDoc,
    ):
        yield


# ------------------------------------------------------------------ run_actions


async def test_run_actions_default_none_propagates_original_error(ready):
    doc = DirectActionDoc(title="plain")
    with pytest.raises(RuntimeError, match="direct sync hook failure") as exc:
        await ActionRegistry.run_actions(doc, Insert, Before, [])
    assert exc.value.__cause__ is None

    with pytest.raises(RuntimeError, match="direct sync hook failure") as exc:
        await ActionRegistry.run_actions(
            doc, Insert, Before, [], on_hook_error=None
        )
    assert exc.value.__cause__ is None

    with pytest.raises(RuntimeError, match="direct async hook failure") as exc:
        await ActionRegistry.run_actions(
            doc, Insert, After, [], on_hook_error=None
        )
    assert exc.value.__cause__ is None


async def test_run_actions_maps_sync_and_async_hook_errors_with_cause(ready):
    doc = DirectActionDoc(title="mapped")
    seen: list[Exception] = []

    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError(
            f"mapped: {type(exc).__name__}",
            hint="Check hook details.",
        )

    with pytest.raises(HookError, match="mapped: RuntimeError") as sync_err:
        await ActionRegistry.run_actions(
            doc, Insert, Before, [], on_hook_error=handler
        )
    assert isinstance(sync_err.value.__cause__, RuntimeError)
    assert str(sync_err.value.__cause__) == "direct sync hook failure"
    assert seen == [sync_err.value.__cause__]

    seen.clear()
    with pytest.raises(HookError, match="mapped: RuntimeError") as async_err:
        await ActionRegistry.run_actions(
            doc, Insert, After, [], on_hook_error=handler
        )
    assert isinstance(async_err.value.__cause__, RuntimeError)
    assert str(async_err.value.__cause__) == "direct async hook failure"
    assert seen == [async_err.value.__cause__]


async def test_run_actions_handler_raising_directly_propagates(ready):
    doc = DirectActionDoc(title="raise-direct")

    def raising_handler(exc: Exception) -> HookError:
        raise HookError(
            f"raised directly for {type(exc).__name__}",
            hint="Handled directly.",
        ) from exc

    with pytest.raises(
        HookError, match="raised directly for RuntimeError"
    ) as caught:
        await ActionRegistry.run_actions(
            doc, Insert, Before, [], on_hook_error=raising_handler
        )
    assert isinstance(caught.value.__cause__, RuntimeError)
    assert str(caught.value.__cause__) == "direct sync hook failure"


async def test_run_actions_handler_returning_same_exception_propagates(ready):
    doc = DirectActionDoc(title="passthrough")
    seen: list[Exception] = []

    def passthrough(exc: Exception) -> Exception:
        seen.append(exc)
        return exc

    with pytest.raises(
        RuntimeError, match="direct sync hook failure"
    ) as caught:
        await ActionRegistry.run_actions(
            doc, Insert, Before, [], on_hook_error=passthrough
        )
    assert seen == [caught.value]
    assert caught.value.__cause__ is None


INVALID_HANDLER_HINT = (
    "Pass a callable taking an Exception and returning an exception, or None."
)


@pytest.mark.parametrize("bad_handler", ["not-callable", 123, True])
async def test_run_actions_refuses_non_callable_on_hook_error(
    ready, bad_handler
):
    doc = DirectActionDoc(title="invalid-handler")
    with pytest.raises(QueryError) as caught:
        await ActionRegistry.run_actions(
            doc, Insert, Before, [], on_hook_error=bad_handler
        )
    assert (
        str(caught.value)
        == f"on_hook_error must be callable or None, got {bad_handler!r}"
    )
    assert caught.value.beanie_hint == INVALID_HANDLER_HINT
    assert caught.value.beanie_code == "query"
    assert doc._called == []

    # Must still refuse even when the direction is excluded
    with pytest.raises(QueryError) as excluded_caught:
        await ActionRegistry.run_actions(
            doc, Insert, Before, [Before], on_hook_error=bad_handler
        )
    assert (
        str(excluded_caught.value)
        == f"on_hook_error must be callable or None, got {bad_handler!r}"
    )
    assert excluded_caught.value.beanie_hint == INVALID_HANDLER_HINT
    assert excluded_caught.value.beanie_code == "query"
    assert doc._called == []


# ----------------------------------------- exception types raised inside hooks


@pytest.mark.parametrize(
    "error_kind, expected_cause",
    [
        ("validation", ValidationError),
        ("beanie", StateError),
        ("pymongo", PyMongoError),
        ("runtime", RuntimeError),
    ],
)
async def test_sync_before_hook_errors_invoke_on_hook_error(
    ready, error_kind, expected_cause
):
    seen: list[Exception] = []

    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError(
            f"hook failed ({type(exc).__name__})",
            hint="Inspect hook logs.",
        )

    doc = SyncBeforeFailure(title="sync", error_kind=error_kind)
    with pytest.raises(HookError) as caught:
        await doc.insert(on_hook_error=handler)

    assert isinstance(caught.value.__cause__, expected_cause)
    assert seen == [caught.value.__cause__]
    assert await SyncBeforeFailure.count() == 0


@pytest.mark.parametrize(
    "error_kind, expected_cause",
    [
        ("validation", ValidationError),
        ("beanie", StateError),
        ("pymongo", PyMongoError),
        ("runtime", RuntimeError),
    ],
)
async def test_async_before_hook_errors_invoke_on_hook_error(
    ready, error_kind, expected_cause
):
    seen: list[Exception] = []

    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError(
            f"async hook failed ({type(exc).__name__})",
            hint="Inspect hook logs.",
        )

    doc = AsyncBeforeFailure(title="async", error_kind=error_kind)
    with pytest.raises(HookError) as caught:
        await doc.insert(on_hook_error=handler)

    assert isinstance(caught.value.__cause__, expected_cause)
    assert seen == [caught.value.__cause__]
    assert await AsyncBeforeFailure.count() == 0


async def test_sync_and_async_after_hooks_invoke_on_hook_error_after_write(
    ready,
):
    seen_sync: list[Exception] = []

    def sync_handler(exc: Exception) -> HookError:
        seen_sync.append(exc)
        return HookError("sync after stopped", hint="Check after hook.")

    sync_doc = SyncAfterFailure(title="written-sync")
    with pytest.raises(HookError, match="sync after stopped") as sync_err:
        await sync_doc.insert(on_hook_error=sync_handler)
    assert isinstance(sync_err.value.__cause__, RuntimeError)
    assert str(sync_err.value.__cause__) == "sync after hook failed"
    assert seen_sync == [sync_err.value.__cause__]
    # Write happened before the after hook ran
    assert await SyncAfterFailure.count() == 1

    seen_async: list[Exception] = []

    def async_handler(exc: Exception) -> HookError:
        seen_async.append(exc)
        return HookError("async after stopped", hint="Check after hook.")

    async_doc = AsyncAfterFailure(title="written-async")
    with pytest.raises(HookError, match="async after stopped") as async_err:
        await async_doc.insert(on_hook_error=async_handler)
    assert isinstance(async_err.value.__cause__, RuntimeError)
    assert str(async_err.value.__cause__) == "async after hook failed"
    assert seen_async == [async_err.value.__cause__]
    assert await AsyncAfterFailure.count() == 1


async def test_parallel_hooks_invoke_on_hook_error(ready):
    seen: list[Exception] = []

    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError("parallel hook stopped", hint="Check parallel hook.")

    with pytest.raises(HookError, match="parallel hook stopped") as single_err:
        await ParallelSingleHook(title="one").insert(on_hook_error=handler)
    assert isinstance(single_err.value.__cause__, RuntimeError)
    assert str(single_err.value.__cause__) == "single parallel hook failed"
    assert seen == [single_err.value.__cause__]

    seen.clear()
    with pytest.raises(HookError, match="parallel hook stopped") as group_err:
        await ParallelGroupHooks(title="two").insert(on_hook_error=handler)
    assert isinstance(group_err.value.__cause__, RuntimeError)
    assert str(group_err.value.__cause__) == "grouped parallel hook failed"
    assert seen == [group_err.value.__cause__]


async def test_before_field_change_hook_invokes_on_hook_error(ready):
    doc = await WatchedFieldDoc(title="draft-doc", status="draft").insert()
    seen: list[Exception] = []

    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError("field hook stopped", hint="Check status transition.")

    doc.status = "forbidden"
    with pytest.raises(HookError, match="field hook stopped") as caught:
        await doc.save_changes(on_hook_error=handler)
    assert isinstance(caught.value.__cause__, RuntimeError)
    assert str(caught.value.__cause__) == "status transition rejected"
    assert seen == [caught.value.__cause__]


async def test_default_none_on_document_write_propagates_hook_error_untouched(
    ready,
):
    with pytest.raises(
        RuntimeError, match="custom hook runtime failure"
    ) as err:
        await SyncBeforeFailure(title="default").insert()
    assert err.value.__cause__ is None

    with pytest.raises(
        RuntimeError, match="custom hook runtime failure"
    ) as err:
        await SyncBeforeFailure(title="explicit-none").insert(
            on_hook_error=None
        )
    assert err.value.__cause__ is None


# ----------------------------------------- non-hook errors MUST NOT invoke it


async def test_document_validation_error_does_not_invoke_on_hook_error(ready):
    seen: list[Exception] = []

    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError("should not be called", hint="Bug.")

    order = ValidatedOrder(sku="SKU-VAL", amount=10)
    bad_amount: Any = "not-an-integer"
    order.amount = bad_amount
    with pytest.raises(ValidationError):
        await order.insert(on_hook_error=handler)
    assert seen == []
    assert order._trace == ["before_validate"]


async def test_validate_on_save_hook_validation_error_invokes_on_hook_error(
    ready,
):
    seen: list[Exception] = []

    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError("validate hook stopped", hint="Check validate hook.")

    with pytest.raises(HookError, match="validate hook stopped") as caught:
        await ValidateHookFailure(sku="SKU-HOOK").insert(on_hook_error=handler)
    assert isinstance(caught.value.__cause__, ValidationError)
    assert seen == [caught.value.__cause__]


async def test_duplicate_key_error_does_not_invoke_on_hook_error(ready):
    seen: list[Exception] = []

    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError("should not be called", hint="Bug.")

    await ValidatedOrder(sku="SKU-DUP", amount=1).insert()
    with pytest.raises(DuplicateKeyError):
        await ValidatedOrder(sku="SKU-DUP", amount=2).insert(
            on_hook_error=handler
        )
    assert seen == []


async def test_document_not_found_and_revision_conflict_do_not_invoke_on_hook_error(
    ready,
):
    seen: list[Exception] = []

    def handler(exc: Exception) -> HookError:
        seen.append(exc)
        return HookError("should not be called", hint="Bug.")

    missing = ValidatedOrder(id=ObjectId(), sku="SKU-MISSING", amount=1)
    with pytest.raises(DocumentNotFoundError):
        await missing.replace(ignore_revision=True, on_hook_error=handler)
    assert seen == []

    first = await ValidatedOrder(sku="SKU-REV", amount=1).insert()
    stale = await ValidatedOrder.get(first.id)
    assert stale is not None
    first.amount = 2
    await first.save()

    stale.amount = 3
    with pytest.raises(RevisionConflictError):
        await stale.save(on_hook_error=handler)
    assert seen == []
