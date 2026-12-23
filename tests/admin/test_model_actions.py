"""Feature tests for ModelAdmin bulk actions: confirmation, execution, journaling, and error handling."""

from __future__ import annotations

import asyncio
import functools
import re
import threading
from collections.abc import Callable, Sequence
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from beanie import Document
from beanie.exceptions import AccessError, JournalError, ModelAdminError
from beanie.platform.access import Mode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import ActionContext, ModelAdmin
from beanie.platform.admin._action_pages import (
    MAX_SELECTED,
    action_failure_text,
    action_label,
)
from beanie.platform.admin._models import ModelCatalog
from tests.support.admin import (
    EMBEDDED_TOKEN,
    SessionClient,
    failpoint_database,
    open_embedded_client,
)
from tests.support.database import init_on
from tests.support.failpoint import failpoint

pytestmark = pytest.mark.feature

TOKEN = EMBEDDED_TOKEN


class Item(Document):
    name: str
    price: float
    archived: bool = False

    class Settings:
        name = "items"


class CountedResult:
    """Action return value carrying a message text and an explicit affected count."""

    def __init__(self, text: str, affected: int) -> None:
        self.text = text
        self.affected = affected

    def __str__(self) -> str:
        return self.text


@pytest.fixture
async def world(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> tuple[
    Callable[..., Any],
    type[ModelAdmin],
    AsyncDatabase[Any],
    list[ActionContext],
]:
    await init_on(scratch_db, Item)
    await scratch_db["items"].insert_many(
        [
            {"name": "Anvil", "price": 30.0},
            {"name": "Hammer", "price": 12.0},
            {"name": "Cheap", "price": 1.0},
        ]
    )
    seen: list[ActionContext] = []

    async def archive(context: ActionContext) -> str:
        """Archive the selected items."""
        seen.append(context)
        await context.model.find({"_id": {"$in": context.ids}}).update(
            {"$set": {"archived": True}}
        )
        return f"Archived {len(context.ids)} items."

    def broken(context: ActionContext) -> None:
        raise RuntimeError("secret internal detail")

    def quiet(context: ActionContext) -> None:
        seen.append(context)

    class ItemAdmin(ModelAdmin):
        actions = [archive, broken, quiet]

    async def start(
        admin: type[ModelAdmin] = ItemAdmin, **options: Any
    ) -> SessionClient:
        return await make_embedded_client(
            options,
            models=[Item],
            registry={Item: admin},
        )

    return start, ItemAdmin, scratch_db, seen


async def _ids_of(db: AsyncDatabase[Any], *names: str) -> list[str]:
    return [
        str(d["_id"])
        async for d in db["items"].find({"name": {"$in": list(names)}})
    ]


async def _run(
    client: SessionClient, collection: str = "items", **form: Any
) -> httpx2.Response:
    return await client.post(
        f"/c/{collection}/action", data=form, headers=TOKEN
    )


def _confirmed(page: str) -> dict[str, Any]:
    action_match = re.search(r'name="action" value="([^"]*)"', page)
    assert action_match is not None
    return {
        "action": action_match.group(1),
        "id": re.findall(r'name="id" value="([^"]*)"', page),
    }


def test_the_label_is_the_docstring_or_the_name() -> None:
    def with_doc(context: ActionContext) -> None:
        """Archive the selected items.

        More text.
        """

    def mark_as_seen(context: ActionContext) -> None:
        pass

    assert action_label(with_doc) == "Archive the selected items"
    assert action_label(mark_as_seen) == "Mark as seen"


async def test_the_list_offers_the_actions_and_a_checkbox_per_row(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, *_ = world
    client = await start()
    html = (await client.get("/c/items")).text
    assert "With the selected" in html
    assert "Archive the selected items" in html
    assert html.count('name="id" value=') == 3


async def test_a_collection_without_actions_shows_no_selection(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, *_ = world

    class Plain(ModelAdmin):
        pass

    client = await start(Plain)
    assert "With the selected" not in (await client.get("/c/items")).text


async def test_an_action_is_confirmed_first_and_nothing_runs_before(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, seen = world
    client = await start()
    chosen = await _ids_of(db, "Anvil", "Hammer")
    page = await _run(client, action="archive", id=chosen)
    assert page.status_code == 200
    assert "2 documents" in page.text
    assert seen == []
    assert await db["items"].count_documents({"archived": True}) == 0


async def test_confirming_runs_it_logs_it_and_shows_its_message(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, seen = world
    client = await start()
    chosen = await _ids_of(db, "Anvil", "Hammer")
    confirm = await _run(client, action="archive", id=chosen)
    done = await client.post(
        "/c/items/action/run", data=_confirmed(confirm.text), headers=TOKEN
    )
    assert done.status_code == 200
    assert "Archived 2 items." in done.text
    assert await db["items"].count_documents({"archived": True}) == 2
    entry = await db[journal_collection(SERVICE_COLLECTION)].find_one(
        {"security": False}
    )
    assert entry is not None
    assert entry["action"] == "action:archive"
    assert entry["status"] == "done"
    assert entry["affected"] is None
    context = seen[0]
    assert isinstance(context, ActionContext)
    assert len(context.ids) == 2


async def test_an_action_with_no_message_still_says_it_is_done(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world
    client = await start()
    chosen = await _ids_of(db, "Anvil")
    done = await client.post(
        "/c/items/action/run",
        data={"action": "quiet", "id": chosen},
        headers=TOKEN,
    )
    assert "Ran on 1 selected documents." in done.text


async def test_ids_of_documents_that_do_not_exist_never_reach_the_action(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, seen = world
    client = await start()
    chosen = [*await _ids_of(db, "Anvil"), "0" * 24]
    page = await _run(client, action="quiet", id=chosen)
    assert "1 document" in page.text
    await client.post(
        "/c/items/action/run",
        data={"action": "quiet", "id": chosen},
        headers=TOKEN,
    )
    assert len(seen[0].ids) == 1


async def test_a_selection_of_only_missing_documents_runs_nothing(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, _, seen = world
    client = await start()
    page = await _run(client, action="quiet", id=["0" * 24])
    assert page.status_code == 404
    assert seen == []


async def test_a_failing_action_is_closed_as_failed_without_leaking_its_error(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world
    client = await start()
    chosen = await _ids_of(db, "Anvil")
    failed = await client.post(
        "/c/items/action/run",
        data={"action": "broken", "id": chosen},
        headers=TOKEN,
    )
    assert failed.status_code == 500
    assert "secret internal detail" not in failed.text
    entry = await db[journal_collection(SERVICE_COLLECTION)].find_one(
        {"security": False}
    )
    assert entry is not None
    assert entry["status"] == "failed"


async def test_the_entry_exists_even_if_the_action_dies_midway(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world
    client = await start()
    await client.post(
        "/c/items/action/run",
        data={"action": "broken", "id": await _ids_of(db, "Anvil")},
        headers=TOKEN,
    )
    assert (
        await db[journal_collection(SERVICE_COLLECTION)].count_documents(
            {"security": False}
        )
        == 1
    )


@pytest.mark.parametrize(
    "form",
    [
        {"action": "nope"},
        {"action": "quiet"},
        {"action": "quiet", "id": ["not-an-id"]},
    ],
)
async def test_bad_requests_are_refused_cleanly(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
    form: dict[str, Any],
) -> None:
    start, *_ = world
    client = await start()
    for path in ("action", "action/run"):
        response = await client.post(
            f"/c/items/{path}", data=form, headers=TOKEN
        )
        assert response.status_code in (400, 404), response.text[:200]


async def test_too_many_selected_documents_are_refused(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, *_ = world
    client = await start()
    many = [f"{i:024x}" for i in range(MAX_SELECTED + 1)]
    response = await _run(client, action="quiet", id=many)
    assert response.status_code == 400
    assert "at most" in response.text


async def test_read_only_mode_runs_no_actions(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, seen = world
    client = await start(mode=Mode.READ_ONLY)
    html = (await client.get("/c/items")).text
    assert "With the selected" not in html
    response = await _run(
        client, action="quiet", id=await _ids_of(db, "Anvil")
    )
    assert response.status_code == 403
    assert seen == []


async def test_a_change_needs_the_csrf_token(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, seen = world
    client = await start()
    response = await client.post(
        "/c/items/action/run",
        data={"action": "quiet", "id": await _ids_of(db, "Anvil")},
    )
    assert response.status_code == 403
    assert seen == []


def test_what_an_action_raised_is_shown_only_when_it_is_safe_to_show() -> None:
    assert "not today" in action_failure_text(AccessError("not today"))
    assert action_failure_text(ValueError("secret detail")) == (
        "the action failed: ValueError"
    )
    assert "secret" not in action_failure_text(RuntimeError("secret"))
    pymongo_text = action_failure_text(PyMongoError("boom"))
    assert "the database refused the request" in pymongo_text
    assert "boom" not in pymongo_text


async def test_an_action_that_the_policy_refused_says_why(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world

    def refused(context: ActionContext) -> None:
        raise AccessError("not today")

    class RefusingAdmin(ModelAdmin):
        actions = [refused]

    client = await start(RefusingAdmin)
    failed = await client.post(
        "/c/items/action/run",
        data={"action": "refused", "id": await _ids_of(db, "Anvil")},
        headers=TOKEN,
    )
    assert failed.status_code == 500
    assert "not today" in failed.text
    entry = await db[journal_collection(SERVICE_COLLECTION)].find_one(
        {"security": False}
    )
    assert entry is not None
    assert entry["status"] == "failed"


async def test_a_model_without_actions_has_no_action_page(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, *_ = world

    class Plain(ModelAdmin):
        pass

    client = await start(Plain)
    for path in ("/c/items/action", "/c/items/action/run"):
        page = await client.post(
            path, data={"action": "x", "id": ["1"]}, headers=TOKEN
        )
        assert page.status_code == 404, path
        assert "There are no actions here" in page.text


async def test_a_collection_the_policy_hides_has_no_action_page(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world
    client = await start(exclude_names=("items",))
    page = await client.post(
        "/c/items/action",
        data={"action": "quiet", "id": await _ids_of(db, "Anvil")},
        headers=TOKEN,
    )
    assert page.status_code in (403, 404)


async def test_an_action_does_not_run_when_the_log_cannot_be_written() -> None:
    seen: list[ActionContext] = []

    def quiet(context: ActionContext) -> None:
        seen.append(context)

    class QuietAdmin(ModelAdmin):
        actions = [quiet]

    async with failpoint_database() as db:
        await init_on(db, Item)
        await db["items"].insert_one({"name": "Anvil", "price": 30.0})
        chosen = await _ids_of(db, "Anvil")
        async with open_embedded_client(
            db, models=[Item], registry={Item: QuietAdmin}
        ) as client:
            await client.get("/c/items")
            async with failpoint(
                db.client,
                data={"failCommands": ["insert"], "errorCode": 13},
            ):
                page = await client.post(
                    "/c/items/action/run",
                    data={"action": "quiet", "id": chosen},
                    headers=TOKEN,
                )
        assert page.status_code == 503
        assert "edit log cannot be written" in page.text
        assert seen == []


async def test_an_action_that_changed_documents_and_raised_a_journal_error_is_not_nothing_changed(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world

    async def half(context: ActionContext) -> None:
        await context.model.find({"_id": {"$in": context.ids}}).update(
            {"$set": {"archived": True}}
        )
        raise JournalError("the log said no")

    class HalfAdmin(ModelAdmin):
        actions = [half]

    client = await start(HalfAdmin)
    page = await client.post(
        "/c/items/action/run",
        data={"action": "half", "id": await _ids_of(db, "Anvil")},
        headers=TOKEN,
    )
    assert page.status_code == 500
    assert "The action failed" in page.text
    assert await db["items"].count_documents({"archived": True}) == 1
    assert "Nothing was changed" not in page.text
    assert "may have changed" in page.text
    entry = await db[journal_collection(SERVICE_COLLECTION)].find_one(
        {"security": False}
    )
    assert entry is not None
    assert entry["status"] == "failed"


async def test_a_log_that_cannot_be_closed_after_the_action_ran_says_it_is_done() -> (
    None
):
    ran: list[int] = []

    def mark_ran(context: ActionContext) -> str:
        ran.append(len(context.ids))
        return "Marked."

    class MarkAdmin(ModelAdmin):
        actions = [mark_ran]

    async with failpoint_database() as db:
        await init_on(db, Item)
        await db["items"].insert_one({"name": "Anvil", "price": 30.0})
        chosen = await _ids_of(db, "Anvil")
        async with open_embedded_client(
            db, models=[Item], registry={Item: MarkAdmin}
        ) as client:
            await client.get("/c/items")
            async with failpoint(
                db.client,
                data={"failCommands": ["update"], "errorCode": 2},
            ):
                page = await client.post(
                    "/c/items/action/run",
                    data={"action": "mark_ran", "id": chosen},
                    headers=TOKEN,
                )
        assert ran == [1]
        assert page.status_code == 200
        assert "Marked." in page.text
        assert "Nothing was changed" not in page.text
        entry = await db[journal_collection(SERVICE_COLLECTION)].find_one(
            {"security": False}
        )
        assert entry is not None
        assert entry["status"] == "pending"


async def test_the_log_holds_the_count_the_action_reports_not_the_selection(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world

    async def archive_all(context: ActionContext) -> CountedResult:
        await context.model.find({}).update({"$set": {"archived": True}})
        return CountedResult("All archived.", 3)

    class CountAdmin(ModelAdmin):
        actions = [archive_all]

    client = await start(CountAdmin)
    page = await client.post(
        "/c/items/action/run",
        data={"action": "archive_all", "id": await _ids_of(db, "Anvil")},
        headers=TOKEN,
    )
    assert "Done on 3 documents." in page.text
    assert "CountedResult" not in page.text
    assert "All archived." not in page.text
    entry = await db[journal_collection(SERVICE_COLLECTION)].find_one(
        {"security": False}
    )
    assert entry is not None
    assert entry["affected"] == 3


async def test_an_action_that_reports_no_count_leaves_the_count_of_the_log_empty(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world
    client = await start()
    page = await client.post(
        "/c/items/action/run",
        data={"action": "quiet", "id": await _ids_of(db, "Anvil", "Hammer")},
        headers=TOKEN,
    )
    assert "Done on" not in page.text
    assert "Ran on 2 selected documents." in page.text
    entry = await db[journal_collection(SERVICE_COLLECTION)].find_one(
        {"security": False}
    )
    assert entry is not None
    assert entry["affected"] is None


NAME_HINT = "Give a def or async def function; wrap a partial in a def."
LAMBDA_HINT = "Use a def with a name, not a lambda."
REPEAT_HINT = "Give each action its own function name."


def _refused(action: Any) -> ModelAdminError:
    class Bad(ModelAdmin):
        actions: Sequence[Any] = [action]

    with pytest.raises(ModelAdminError) as caught:
        ModelCatalog.build([Item], {Item: Bad})
    return caught.value


def test_a_partial_has_no_name_and_is_refused_at_the_start() -> None:
    def one(context: ActionContext) -> None:
        pass

    action = functools.partial(one)
    error = _refused(action)
    assert str(error) == (
        f"Bad.actions: {action!r} is not a function with a name"
    )
    assert error.beanie_hint == NAME_HINT


def test_something_not_callable_is_refused_at_the_start() -> None:
    error = _refused("not callable")
    assert str(error) == (
        "Bad.actions: 'not callable' is not a function with a name"
    )
    assert error.beanie_hint == NAME_HINT


def test_a_lambda_is_refused_at_the_start() -> None:
    error = _refused(lambda context: None)
    assert str(error) == (
        "Bad.actions: the function '<lambda>' has no usable name"
    )
    assert error.beanie_hint == LAMBDA_HINT


def test_two_actions_with_one_name_are_refused_at_the_start() -> None:
    def one(context: ActionContext) -> None:
        pass

    def other(context: ActionContext) -> None:
        pass

    other.__name__ = "one"

    class Twice(ModelAdmin):
        actions = [one, other]

    with pytest.raises(ModelAdminError) as caught:
        ModelCatalog.build([Item], {Item: Twice})
    assert str(caught.value) == "Twice.actions: two actions are named 'one'"
    assert caught.value.beanie_hint == REPEAT_HINT


async def test_a_plain_function_action_runs_off_the_event_loop(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world
    threads: list[int] = []

    def slow(context: ActionContext) -> None:
        threads.append(threading.get_ident())

    async def fast(context: ActionContext) -> None:
        await asyncio.sleep(0)
        threads.append(threading.get_ident())

    class ThreadAdmin(ModelAdmin):
        actions = [slow, fast]

    client = await start(ThreadAdmin)
    chosen = await _ids_of(db, "Anvil")
    for name in ("slow", "fast"):
        done = await client.post(
            "/c/items/action/run",
            data={"action": name, "id": chosen},
            headers=TOKEN,
        )
        assert done.status_code == 200
    assert threads[0] != threading.get_ident()
    assert threads[1] == threading.get_ident()


async def test_an_async_action_wrapped_by_a_decorator_is_awaited(
    world: tuple[
        Callable[..., Any],
        type[ModelAdmin],
        AsyncDatabase[Any],
        list[ActionContext],
    ],
) -> None:
    start, _, db, _ = world

    def decorated(
        function: Callable[[ActionContext], Any],
    ) -> Callable[[ActionContext], Any]:
        @functools.wraps(function)
        def inner(context: ActionContext) -> Any:
            return function(context)

        return inner

    @decorated
    async def archive_wrapped(context: ActionContext) -> str:
        await context.model.find({"_id": {"$in": context.ids}}).update(
            {"$set": {"archived": True}}
        )
        return "Wrapped and done."

    class WrappedAdmin(ModelAdmin):
        actions = [archive_wrapped]

    client = await start(WrappedAdmin)
    page = await client.post(
        "/c/items/action/run",
        data={"action": "archive_wrapped", "id": await _ids_of(db, "Anvil")},
        headers=TOKEN,
    )
    assert page.status_code == 200
    assert "Wrapped and done." in page.text
    assert await db["items"].count_documents({"archived": True}) == 1
    entry = await db[journal_collection(SERVICE_COLLECTION)].find_one(
        {"security": False}
    )
    assert entry is not None
    assert entry["status"] == "done"
