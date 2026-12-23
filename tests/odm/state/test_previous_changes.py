"""`beanie_state.previous_changes()`: what the last save changed. Which answer
it gives, what the changes look like, which operations move the last step."""

import copy
import pickle

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import StateManagementOffError, StateNotSavedError
from tests.support.database import init

pytestmark = pytest.mark.feature


class TicketDetail(BaseModel):
    count: int = 0
    items: list[int] = Field(default_factory=list)


class Ticket(Document):
    amount: int = 0
    title: str = Field(default="", alias="headline")
    detail: TicketDetail = Field(default_factory=TicketDetail)
    tags: list[str] = Field(default_factory=list)
    stock: dict[str, int] = Field(default_factory=dict)

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class TicketWithoutPrevious(Document):
    amount: int = 0

    class Settings:
        use_state_management = True


class UntrackedTicket(Document):
    amount: int = 0


class ReplacingTicket(Document):
    detail: TicketDetail = Field(default_factory=TicketDetail)
    stock: dict[str, int] = Field(default_factory=dict)

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        state_management_replace_objects = True


class OptionalTicket(Document):
    # a field that is dropped from the row comes back as its default, so the
    # fields that the tests set to None have None as their default
    amount: int | None = None
    priority: int | None = 2
    rank: int | None = Field(default=None, alias="rk")
    detail: TicketDetail | None = None

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        keep_nulls = False


class NullableTicket(Document):
    amount: int | None = 1
    priority: int | None = 2

    class Settings:
        use_state_management = True
        state_management_save_previous = True


@pytest.fixture
async def database():
    async with init(
        Ticket,
        TicketWithoutPrevious,
        UntrackedTicket,
        ReplacingTicket,
        OptionalTicket,
        NullableTicket,
    ) as database:
        yield database


# Which answer


async def test_state_management_off_is_an_error_even_when_never_saved(
    database,
):
    document = UntrackedTicket()
    with pytest.raises(StateManagementOffError):
        document.beanie_state.previous_changes()

    saved = await UntrackedTicket().insert()
    with pytest.raises(StateManagementOffError):
        saved.beanie_state.previous_changes()
    with pytest.raises(StateManagementOffError):
        saved.beanie_state.previous_changes()


def test_the_missing_snapshot_comes_before_save_previous_off(database):
    document = TicketWithoutPrevious()
    with pytest.raises(StateNotSavedError):
        document.beanie_state.previous_changes()


# PIN NO VALUE (F5): the class of the error for "save_previous is off while a
# snapshot exists" waits for Roman's answer.
async def test_one_snapshot_gives_an_empty_dict(database):
    inserted = await Ticket().insert()
    loaded = await Ticket.get(inserted.id)

    found = await Ticket.find_one(Ticket.id == inserted.id)
    everything = await Ticket.find_all().to_list()

    assert inserted.beanie_state.previous_changes() == {}
    assert loaded.beanie_state.previous_changes() == {}
    assert found.beanie_state.previous_changes() == {}
    assert everything[0].beanie_state.previous_changes() == {}


# What the changes look like


async def test_the_example_of_the_note(database):
    doc = await Ticket().insert()
    doc.amount = 1
    await doc.save_changes()

    doc.amount = 2
    doc.title = "z"
    doc.detail.count = 5
    doc.detail.items.append(3)
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {
        "amount": 2,
        "headline": "z",
        "detail.count": 5,
        "detail.items": [3],
    }

    doc.amount = 3
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"amount": 3}


async def test_a_list_gives_the_whole_new_list(database):
    doc = await Ticket(tags=["x"]).insert()
    doc.tags.append("y")
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"tags": ["x", "y"]}

    doc.tags.remove("x")
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"tags": ["y"]}


async def test_a_removed_dict_key_is_named_as_none(database):
    doc = await Ticket(stock={"k": 1, "j": 2}).insert()
    del doc.stock["k"]
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"stock.k": None}


async def test_replace_objects_gives_the_top_level_field_whole(database):
    doc = await ReplacingTicket(
        detail=TicketDetail(count=1), stock={"k": 1}
    ).insert()
    doc.detail.count = 2
    doc.stock["j"] = 3
    await doc.save_changes()

    previous = doc.beanie_state.previous_changes()

    assert previous["detail"] == {"count": 2, "items": []}
    assert previous["stock"] == {"k": 1, "j": 3}
    assert "detail.count" not in previous


# Which operations move the last step


async def test_save_changes_with_nothing_changed_takes_no_new_step(database):
    doc = await Ticket().insert()
    doc.amount = 7
    await doc.save_changes()
    before = doc.beanie_state.previous_changes()

    await doc.save_changes()

    assert before == {"amount": 7}
    assert doc.beanie_state.previous_changes() == before


async def test_save_takes_a_step(database):
    doc = await Ticket().insert()
    doc.amount = 8
    await doc.save()

    assert doc.beanie_state.previous_changes() == {"amount": 8}


async def test_set_that_changes_a_field_is_the_last_step(database):
    doc = await Ticket().insert()

    await doc.set({Ticket.amount: 11})

    assert doc.beanie_state.previous_changes() == {"amount": 11}


async def test_unsaved_changes_do_not_count(database):
    doc = await Ticket().insert()
    doc.amount = 5
    await doc.save_changes()

    doc.amount = 6
    doc.title = "later"

    assert doc.beanie_state.previous_changes() == {"amount": 5}


@pytest.mark.parametrize(
    "duplicate",
    [copy.copy, copy.deepcopy, lambda d: pickle.loads(pickle.dumps(d))],
    ids=["copy", "deepcopy", "pickle"],
)
async def test_copies_and_pickles_give_the_same_answer(database, duplicate):
    doc = await Ticket().insert()
    doc.amount = 5
    doc.detail.count = 2
    await doc.save_changes()

    twin = duplicate(doc)
    assert (
        twin.beanie_state.previous_changes()
        == doc.beanie_state.previous_changes()
    )


async def test_the_result_is_a_new_dict_and_the_call_is_pure(database):
    doc = await Ticket().insert()
    doc.amount = 5
    await doc.save_changes()
    first = doc.beanie_state.previous_changes()

    first["amount"] = 99
    first["extra"] = 1

    assert doc.beanie_state.previous_changes() == {"amount": 5}
    assert doc.amount == 5
    assert doc.beanie_state.previous_changes() == {"amount": 5}


# A field that is no longer stored


async def test_a_field_set_to_none_is_named_with_keep_nulls_on(database):
    doc = await NullableTicket().insert()
    doc.amount = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"amount": None}


async def test_a_field_set_to_none_is_named_with_keep_nulls_off(database):
    doc = await OptionalTicket(amount=1).insert()
    doc.amount = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"amount": None}


async def test_a_nested_field_set_to_none_with_keep_nulls_off(database):
    doc = await OptionalTicket(detail=TicketDetail(count=1)).insert()
    doc.detail = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"detail": None}


async def test_an_aliased_field_set_to_none_with_keep_nulls_off(database):
    doc = await OptionalTicket(rk=3).insert()
    doc.rank = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"rk": None}


async def test_a_none_field_that_gets_a_value_with_keep_nulls_off(database):
    doc = await OptionalTicket(amount=None).insert()
    doc.amount = 5
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"amount": 5}


async def test_a_field_that_stays_none_is_not_listed(database):
    doc = await OptionalTicket(amount=None).insert()
    doc.priority = 10
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"priority": 10}
