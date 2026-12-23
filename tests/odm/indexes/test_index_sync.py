"""What `init_beanie` does with the indexes of a model at start
(docs/odm/indexes.md "What happens at start", docs/odm/init.md "Indexes"):
creating what is missing, leaving alone what is in the database but not in the
model, dropping only when it is allowed, and the arguments that switch the
step off. The commands the server gets are counted with a real driver
listener."""

from typing import Annotated

import pytest
from pymongo import ASCENDING, DESCENDING, TEXT, IndexModel
from pymongo.collation import Collation

from beanie import Document
from beanie.fields import Indexed
from tests.support.database import init, init_on, scratch_database
from tests.support.indexes import (
    ID_INDEX,
    IndexCommandLog,
    index_names,
    index_state,
)

pytestmark = pytest.mark.feature

LOCALE = "en"
STRENGTH = 2
SECOND_STRENGTH = 3


class Post(Document):
    slug: Annotated[str, Indexed(unique=True)] = ""


class Stock(Document):
    sku: Annotated[str, Indexed(unique=True)] = ""
    tag: Annotated[str, Indexed()] = ""
    notes: Annotated[str, Indexed(index_type=TEXT)] = ""
    aisle: int = 0
    shelf: int = 0

    class Settings:
        indexes = [
            IndexModel(
                [("aisle", ASCENDING), ("shelf", DESCENDING)],
                name="aisle_shelf",
            )
        ]


class Receipt(Document):
    number: int = 0

    class Settings:
        indexes = [IndexModel([("number", 1), ("_id", 1)], name="number_id")]


class Ticket(Document):
    plate: Annotated[str, Indexed(unique=True)] | None = None

    class Settings:
        is_root = True


class ExpressTicket(Ticket):
    lane: int = 0


class Keeper(Document):
    owner: Annotated[str, Indexed()] = ""


class Empty(Document):
    note: str = ""


class Quiet(Document):
    owner: Annotated[str, Indexed()] = ""


class Parcel(Document):
    weight: int = 0

    class Settings:
        indexes = [IndexModel([("weight", 1)], name="by_weight")]


class Fast(Document):
    owner: Annotated[str, Indexed()] = ""
    weight: int = 0

    class Settings:
        indexes = [IndexModel([("weight", 1)], name="by_weight")]


def named(collation: Collation | None, **options: bool) -> type[Document]:
    """The same class again, as a program that is started once more declares
    it: one module and one qualified name, another declaration of the index."""
    arguments = {} if collation is None else {"collation": collation}
    index = IndexModel(
        [("name", ASCENDING)], name="name_ci", **arguments, **options
    )

    class Named(Document):
        name: str

        class Settings:
            indexes = [index]

    return Named


async def test_a_second_start_changes_no_index_and_sends_no_index_command():
    log = IndexCommandLog()
    async with scratch_database("sync", listeners=[log]) as database:
        await init_on(database, Stock)
        before = await index_state(Stock.get_pymongo_collection())
        assert log.commands != []
        log.clear()

        await init_on(database, Stock, allow_index_dropping=True)
        await init_on(database, Stock)
        after = await index_state(Stock.get_pymongo_collection())

    assert log.commands == []
    assert after == before
    assert sorted(before) == [
        "_id_",
        "aisle_shelf",
        "notes_text",
        "sku_1",
        "tag_1",
    ]


async def test_a_declared_compound_index_with_the_id_is_not_created_twice():
    log = IndexCommandLog()
    async with scratch_database("sync", listeners=[log]) as database:
        await init_on(database, Receipt)
        log.clear()

        await init_on(database, Receipt)
        await init_on(database, Receipt, allow_index_dropping=True)
        names = sorted(
            await Receipt.get_pymongo_collection().index_information()
        )

    assert log.commands == []
    assert names == [ID_INDEX, "number_id"]


async def test_the_indexes_of_a_class_family_are_not_made_again_at_a_second_start():
    log = IndexCommandLog()
    async with scratch_database("sync", listeners=[log]) as database:
        await init_on(database, Ticket, ExpressTicket)
        before = await index_state(Ticket.get_pymongo_collection())
        log.clear()

        await init_on(
            database, Ticket, ExpressTicket, allow_index_dropping=True
        )
        after = await index_state(Ticket.get_pymongo_collection())

    assert log.commands == []
    assert after == before


async def test_an_index_that_is_in_the_database_but_not_in_the_model_stays():
    log = IndexCommandLog()
    async with scratch_database("sync", listeners=[log]) as database:
        await database["Post"].create_index("views", name="by_hand")
        log.clear()

        await init_on(database, Post)
        await init_on(database, Post)
        names = await index_names(database["Post"])

    assert names == ["by_hand", "slug_1"]
    assert [name for name, _ in log.commands if name == "dropIndexes"] == []


async def test_dropping_replaces_an_index_of_the_same_name_with_other_options():
    class Strict(Document):
        email: str = ""

        class Settings:
            indexes = [
                IndexModel([("email", 1)], name="by_email", unique=True)
            ]

    log = IndexCommandLog()
    async with scratch_database("sync", listeners=[log]) as database:
        await database["Strict"].create_index("email", name="by_email")
        log.clear()

        await init_on(database, Strict, allow_index_dropping=True)
        state = await index_state(database["Strict"])

    assert log.commands == [
        ("dropIndexes", "by_email"),
        ("createIndexes", ["by_email"]),
    ]
    assert state["by_email"] == {"key": [("email", 1)], "unique": True}


async def test_dropping_removes_the_undeclared_indexes_and_never_the_id_index():
    async with scratch_database("sync") as database:
        await database["Keeper"].create_index("zz", name="by_hand")
        await database["Keeper"].create_index("yy", name="other_hand")

        await init_on(database, Keeper, allow_index_dropping=True)
        names = sorted(await database["Keeper"].index_information())

    assert names == [ID_INDEX, "owner_1"]


async def test_a_class_without_indexes_makes_no_collection_also_when_dropping_is_on():
    async with init(Empty) as thrown:
        first = await thrown.database.list_collection_names()
        await init_on(thrown.database, Empty, allow_index_dropping=True)
        second = await thrown.database.list_collection_names()

    assert "Empty" not in first
    assert "Empty" not in second


async def test_skip_indexes_touches_no_index_also_when_dropping_is_on():
    async with init(Quiet, skip_indexes=True) as thrown:
        before = await thrown.database.list_collection_names()
        await thrown.database["Quiet"].create_index("zz", name="by_hand")

        await init_on(
            thrown.database,
            Quiet,
            skip_indexes=True,
            allow_index_dropping=True,
        )
        await Quiet(owner="x").insert()
        names = await index_names(thrown.database["Quiet"])

    assert "Quiet" not in before
    assert names == ["by_hand"]


async def test_skip_indexes_leaves_the_settings_indexes_alone_too():
    async with init(Parcel, skip_indexes=True) as thrown:
        await Parcel(weight=3).insert()
        names = sorted(await index_state(thrown.database["Parcel"]))

    assert names == [ID_INDEX]


async def test_fast_start_makes_no_index_and_no_collection():
    async with init(Fast, fast_start=True) as thrown:
        before = await thrown.database.list_collection_names()
        await Fast(owner="x", weight=1).insert()
        names = sorted(await index_state(thrown.database["Fast"]))

    assert "Fast" not in before
    assert names == [ID_INDEX]


@pytest.mark.parametrize(
    "collation",
    [
        Collation(locale=LOCALE),
        Collation(locale=LOCALE, strength=STRENGTH),
        Collation(locale=LOCALE, strength=STRENGTH, caseLevel=False),
        Collation(locale=LOCALE, numericOrdering=True, strength=1),
    ],
    ids=["locale only", "strength", "case level", "numeric ordering"],
)
async def test_an_unchanged_collation_is_not_dropped_and_created_again(
    collation,
):
    log = IndexCommandLog()
    async with scratch_database("collation", listeners=[log]) as database:
        await init_on(database, named(collation), allow_index_dropping=True)
        log.clear()

        await init_on(database, named(collation), allow_index_dropping=True)

    assert log.commands == []


async def test_options_written_as_false_do_not_make_the_index_new():
    collation = Collation(locale=LOCALE, strength=STRENGTH)
    log = IndexCommandLog()
    async with scratch_database("collation", listeners=[log]) as database:
        await init_on(
            database,
            named(collation, unique=False, sparse=False),
            allow_index_dropping=True,
        )
        log.clear()

        await init_on(
            database,
            named(collation, unique=False, sparse=False),
            allow_index_dropping=True,
        )

    assert log.commands == []


async def test_a_unique_index_with_a_collation_is_kept():
    collation = Collation(locale=LOCALE, strength=STRENGTH)
    log = IndexCommandLog()
    async with scratch_database("collation", listeners=[log]) as database:
        await init_on(
            database,
            named(collation, unique=True),
            allow_index_dropping=True,
        )
        log.clear()

        await init_on(
            database,
            named(collation, unique=True),
            allow_index_dropping=True,
        )

    assert log.commands == []


FIRST = Collation(locale=LOCALE, strength=STRENGTH)


@pytest.mark.parametrize(
    "before, after",
    [
        (
            (FIRST, {}),
            (Collation(locale=LOCALE, strength=SECOND_STRENGTH), {}),
        ),
        ((FIRST, {}), (Collation(locale="fr", strength=STRENGTH), {})),
        ((None, {}), (FIRST, {})),
        ((FIRST, {"unique": True}), (FIRST, {"unique": False})),
    ],
    ids=["strength", "locale", "collation added", "unique turned off"],
)
async def test_a_changed_index_is_dropped_and_created_again(before, after):
    log = IndexCommandLog()
    async with scratch_database("collation", listeners=[log]) as database:
        await init_on(
            database,
            named(before[0], **before[1]),
            allow_index_dropping=True,
        )
        log.clear()

        await init_on(
            database, named(after[0], **after[1]), allow_index_dropping=True
        )

    assert [name for name, _ in log.commands] == [
        "dropIndexes",
        "createIndexes",
    ]


@pytest.mark.parametrize(
    "before, after, option, expected",
    [
        (
            Collation(locale=LOCALE, strength=STRENGTH),
            Collation(locale=LOCALE),
            "strength",
            3,
        ),
        (
            Collation(locale=LOCALE, numericOrdering=True),
            Collation(locale=LOCALE),
            "numericOrdering",
            False,
        ),
        (
            Collation(locale=LOCALE, strength=STRENGTH, caseLevel=True),
            Collation(locale=LOCALE, strength=STRENGTH),
            "caseLevel",
            False,
        ),
    ],
    ids=[
        "strength back to default",
        "numericOrdering back to default",
        "caseLevel back to default",
    ],
)
async def test_collation_dropping_a_declared_key_recreates_the_index(
    before, after, option, expected
):
    log = IndexCommandLog()
    async with scratch_database("collation", listeners=[log]) as database:
        await init_on(database, named(before), allow_index_dropping=True)
        log.clear()

        second = named(after)
        await init_on(database, second, allow_index_dropping=True)
        info = await database[
            second.beanie_model.collection_name
        ].index_information()

    assert [name for name, _ in log.commands] == [
        "dropIndexes",
        "createIndexes",
    ]
    assert info["name_ci"]["collation"][option] == expected
