"""docs/odm/update.md, the sentences about the update of a query: the method
forms, the scope, chained calls, the revision and `replace_one` (BEANI-2362:
Q-F32, Q-F36 and the history sentences of Q-F37). Each sentence is run on a
real server first and then looked up in the page."""

from datetime import datetime
from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import RevisionConflictError, UpdateError
from beanie.fields import where
from beanie.operators import Inc, Set
from beanie.queries import UpdateMany, UpdateOne, UpdateResponse
from tests.support.commands import CommandLog
from tests.support.database import init_on, scratch_database
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "update.md"

METHOD_FORMS = (
    "A query has `set()`, `inc()` and `current_date()` too. They are the "
    "method forms of the operators `Set`, `Inc` and `CurrentDate` and take "
    "the same options: `Product.find(Product.stock > 0).inc({Product.stock: "
    "1})`. `update_many()` is another name for `update()` on a `find()` "
    "query, and `update_one()` is the name on a `find_one()` query."
)
QUERY_SCOPE = (
    "The update of a query has the scope of `find()`: a soft deleted "
    "document is not changed unless the query has `with_deleted=True`, and a "
    "class of an inheritance family changes only its own documents unless "
    "the query has `with_children=True`."
)
CHAINED = (
    "Calling `update()` again on a query adds to it: the operators are "
    "merged, and a driver argument of a later call (`comment`, `hint`, "
    "`array_filters`) wins over the same name of an earlier call, so a later "
    "`array_filters` replaces the earlier list: give all the filters in one "
    "call. A filter that only a later call gives still counts for the names "
    "of an earlier call. A step never changes the query it was called on: it "
    "returns a new query."
)
REVISION_OF_A_QUERY = (
    "A query update runs no action, but a model with `use_revision` still "
    "gets a new revision on every row it changes (see [Revision]"
    "(revision.md))."
)
REVISION_OF_REPLACE = (
    "On a model with `use_revision`, `replace_one()` writes a new revision "
    "and sets it on the replacement object."
)


class Product(Document):
    name: str
    stock: int = 0
    price: float = 0.0
    checked: datetime | None = None

    class Settings:
        name = "doc_update_sentences_product"


class Line(BaseModel):
    qty: int


class Basket(Document):
    label: str = ""
    lines: list[Line] = []

    class Settings:
        name = "doc_update_sentences_basket"


class Note(Document):
    text: str
    rank: int = 0

    class Settings:
        name = "doc_update_sentences_note"
        use_soft_delete = True


class Vehicle(Document):
    wheels: int = 0

    class Settings:
        is_root = True
        name = "doc_update_sentences_vehicle"


class Car(Vehicle):
    pass


class Ledger(Document):
    owner: str
    balance: int = 0

    class Settings:
        name = "doc_update_sentences_ledger"
        use_revision = True


def text() -> str:
    return " ".join(PAGE.read_text(encoding="utf8").split())


async def test_a_query_has_the_method_forms_and_the_two_names(fresh: Any):
    await fresh(Product)
    await Product.insert_many(
        [Product(name="a", stock=1), Product(name="b", stock=2)]
    )
    await Product.find(Product.name == "a").set({Product.price: 5.0})
    await Product.find(Product.name == "a").inc({Product.stock: 10})
    await Product.find(Product.name == "a").current_date(
        {Product.checked: True}
    )
    first = await Product.find_one(Product.name == "a")
    assert first is not None
    assert (first.price, first.stock) == (5.0, 11)
    assert first.checked is not None
    renamed = await Product.find_one(Product.name == "b").set(
        {Product.price: 7.0}, response_type=UpdateResponse.NEW_DOCUMENT
    )
    assert renamed.price == 7.0
    many = Product.find().update_many(Inc({Product.stock: 1}))
    one = Product.find_one(Product.name == "b").update_one(
        Set({Product.price: 8.0})
    )
    assert isinstance(many, UpdateMany)
    assert isinstance(one, UpdateOne)
    assert (await many).modified_count == 2
    assert (await one).modified_count == 1
    assert METHOD_FORMS in text()


async def test_a_query_update_has_the_scope_of_find(fresh: Any):
    await fresh(Note, Vehicle, Car)
    live = await Note(text="live").insert()
    gone = await Note(text="gone").insert()
    await gone.delete()
    await Vehicle(wheels=2).insert()
    await Car(wheels=4).insert()
    changed = await Note.find().update(Set({Note.rank: 9}))
    assert changed.matched_count == 1
    assert (await Note.get(live.id)).rank == 9
    assert (await Note.get(gone.id, with_deleted=True)).rank == 0
    with_deleted = await Note.find(with_deleted=True).update(
        Inc({Note.rank: 1})
    )
    assert with_deleted.matched_count == 2
    assert (
        await Vehicle.find().update(Inc({Vehicle.wheels: 1}))
    ).matched_count == 1
    assert (await Car.find().update(Inc({Car.wheels: 1}))).matched_count == 1
    both = await Vehicle.find(with_children=True).update(
        Inc({Vehicle.wheels: 1})
    )
    assert both.matched_count == 2
    assert QUERY_SCOPE in text()


async def test_chained_updates_merge_the_operators_and_the_later_name_wins():
    log = CommandLog()
    async with scratch_database("update", listeners=[log]) as database:
        await init_on(database, Basket)
        await Basket(label="a", lines=[Line(qty=1), Line(qty=9)]).insert()
        low = {"low.qty": {"$lt": 5}}
        base = Basket.find_one().update(
            Set({where(Basket.lines, "low").qty: 0}),
            comment="first",
            array_filters=[low],
        )
        step = base.update(Set({Basket.label: "b"}), comment="second")
        assert step is not base
        log.clear()
        await step
        sent = [c for c in log.commands if "updates" in c]
        assert sent[0]["comment"] == "second"
        assert sent[0]["updates"][0]["arrayFilters"] == [low]
        assert sent[0]["updates"][0]["u"] == {
            "$set": {"lines.$[low].qty": 0, "label": "b"}
        }
        # the later array_filters replaces the earlier list
        with pytest.raises(UpdateError, match="has no filter for it"):
            await base.update(
                Set({where(Basket.lines, "high").qty: 100}),
                array_filters=[{"high.qty": {"$gt": 5}}],
            )
        # a filter that only the later call gives counts for the earlier name
        without = Basket.find_one().update(
            Set({where(Basket.lines, "low").qty: 0})
        )
        await without.update(Set({Basket.label: "c"}), array_filters=[low])
        stored = await Basket.find_one()
        assert stored is not None
        assert [line.qty for line in stored.lines] == [0, 9]
        log.clear()
        await base
        sent = [c for c in log.commands if "updates" in c]
        assert sent[0]["comment"] == "first"
    assert CHAINED in text()


async def test_a_query_update_writes_a_new_revision_and_runs_no_action(
    fresh: Any,
):
    await fresh(Ledger)
    stale = await Ledger(owner="Ann", balance=1).insert()
    await Ledger.find(Ledger.owner == "Ann").update(Inc({Ledger.balance: 1}))
    stale.balance = 99
    with pytest.raises(RevisionConflictError):
        await stale.save()
    assert REVISION_OF_A_QUERY in text()


async def test_replace_one_writes_a_new_revision_on_the_replacement(
    fresh: Any,
):
    await fresh(Ledger)
    stored = await Ledger(owner="Ann", balance=1).insert()
    before = stored.beanie_state.revision_id
    replacement = Ledger(owner="Ann", balance=5)
    await Ledger.find_one(Ledger.owner == "Ann").replace_one(replacement)
    row = await Ledger.find_one(Ledger.owner == "Ann")
    assert row is not None
    assert replacement.beanie_state.revision_id is not None
    assert replacement.beanie_state.revision_id != before
    assert row.beanie_state.revision_id == replacement.beanie_state.revision_id
    assert REVISION_OF_REPLACE in text()


def test_the_page_keeps_no_history_sentence():
    page = text()
    assert "as before" not in page
    assert "before, `max_time_ms` reached the driver" not in page
    assert "(Before, `on_insert=None`" not in page
