"""`replace(**pymongo_kwargs)` passes checked driver arguments (`comment`,
`let`, `bypass_document_validation`, ...) to the driver's replace command and
refuses unknown or Beanie-owned keywords first, before validation and hooks."""

import pytest
from pydantic import Field
from pymongo import monitoring

from beanie import Document
from beanie.actions import Replace, before_event
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Product(Document):
    name: str
    price: float = 0


class Ledger(Document):
    entries: int = Field(default=0)

    class Settings:
        validate_on_save = True

    @before_event(Replace)
    def remember_the_hook(self) -> None:
        CALLS.append("hook")


class CommandLog(monitoring.CommandListener):
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name in {"update", "findAndModify", "bulkWrite"}:
            self.sent.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


@pytest.fixture
async def stored():
    async with init(Ledger):
        ledger = await Ledger(entries=1).insert()
        CALLS.clear()
        yield ledger
    CALLS.clear()


async def test_replace_passes_driver_arguments_to_the_driver():
    log = CommandLog()
    async with scratch_database(listeners=[log]) as database:
        await init_on(database, Product)
        product = await Product(name="Tea").insert()
        log.sent.clear()

        product.price = 4
        await product.replace(
            comment="a replace",
            let={"floor": 1},
            bypass_document_validation=True,
        )

        commands = [c for c in log.sent if c.get("comment") == "a replace"]
        assert len(commands) == 1
        assert commands[0]["let"] == {"floor": 1}
        assert commands[0]["bypassDocumentValidation"] is True
        stored_product = await Product.get(product.id)
        assert stored_product is not None
        assert stored_product.price == 4


async def test_replace_refuses_unknown_keyword_before_validation_and_hooks(
    stored,
):
    stored.__dict__["entries"] = "not a number"

    with pytest.raises(QueryError, match="'foo'") as caught:
        await stored.replace(foo=1)

    assert "replace()" in caught.value.beanie_hint
    assert CALLS == []


@pytest.mark.parametrize(
    "name", ["upsert", "filter", "replacement", "namespace"]
)
async def test_replace_refuses_beanie_owned_arguments(stored, name):
    with pytest.raises(QueryError, match="set by Beanie itself") as caught:
        await stored.replace(**{name: 1})

    assert repr(name) in str(caught.value)
    assert f"Remove {name!r}" in caught.value.beanie_hint
    assert "replace()" in caught.value.beanie_hint
    assert CALLS == []


@pytest.mark.parametrize(
    "name, value",
    [
        ("comment", "x"),
        ("let", {"a": 1}),
        ("bypass_document_validation", True),
    ],
)
async def test_queued_replace_refuses_arguments_not_on_replace_one_first(
    stored, name, value
):
    stored.__dict__["entries"] = "not a number"

    async with BulkWriter() as writer:
        with pytest.raises(QueryError, match=name) as caught:
            await stored.replace(bulk_writer=writer, **{name: value})

    assert "replace() with a bulk_writer" in caught.value.beanie_hint
    assert CALLS == []


async def test_queued_replace_forwards_replace_one_driver_argument():
    log = CommandLog()
    async with scratch_database(listeners=[log]) as database:
        await init_on(database, Product)
        product = await Product(name="Tea", price=1).insert()
        log.sent.clear()

        product.price = 9
        async with BulkWriter() as writer:
            await product.replace(bulk_writer=writer, hint="_id_")

        refreshed = await Product.get(product.id)
        assert refreshed is not None
        assert refreshed.price == 9

        # Verify hint="_id_" was actually sent to MongoDB (works for both
        # update and client bulkWrite commands).
        hints = [
            entry.get("hint")
            for cmd in log.sent
            for entry in (cmd.get("updates") or cmd.get("ops") or [])
            if isinstance(entry, dict)
        ]
        assert "_id_" in hints
