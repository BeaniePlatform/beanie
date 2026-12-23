"""`save(**pymongo_kwargs)` hands its driver arguments (`comment`, `let`,
`bypass_document_validation`) to the write command that replaces the row, for
a stored document and for a new one that the save inserts."""

import pytest
from pymongo import monitoring

from beanie import Document
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    price: float = 0


class CommandLog(monitoring.CommandListener):
    """A real command listener of the driver: the write commands of the
    collection of the test."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name in {"update", "findAndModify", "insert"}:
            self.sent.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


async def test_save_gives_comment_and_let_to_the_driver():
    log = CommandLog()
    async with scratch_database(listeners=[log]) as database:
        await init_on(database, Product)
        product = await Product(name="Tea").insert()
        log.sent.clear()

        product.price = 3
        await product.save(
            comment="a save",
            let={"floor": 1},
            bypass_document_validation=True,
        )

        commands = [c for c in log.sent if c.get("comment") == "a save"]
        assert len(commands) == 1
        assert commands[0]["let"] == {"floor": 1}
        assert commands[0]["bypassDocumentValidation"] is True
        assert (await Product.get(product.id)).price == 3


async def test_save_of_a_new_document_gives_the_comment_to_the_driver():
    log = CommandLog()
    async with scratch_database(listeners=[log]) as database:
        await init_on(database, Product)

        await Product(name="Tea").save(comment="first save")

        assert any(c.get("comment") == "first save" for c in log.sent)
