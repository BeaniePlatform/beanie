"""`Settings.indexes`, with the marks of the fields and with child classes
(docs/odm/indexes.md "Index on several fields" and "Indexes in child classes",
docs/odm/inheritance.md "Limits"): what a child takes from its parent, the
`merge_indexes` switch and which index wins when two declare the same keys."""

import logging
from typing import Annotated

import pytest
from pymongo import IndexModel
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.fields import Indexed
from tests.support.database import init
from tests.support.indexes import index_names, index_state

pytestmark = pytest.mark.feature

LOGGER_FAMILY = "beanie"


class Profile(Document):
    handle: Annotated[str, Indexed()] = ""

    class Settings:
        indexes = [IndexModel([("handle", 1)], name="handle_1", unique=True)]


class RenamedProfile(Document):
    handle: Annotated[str, Indexed()] = ""

    class Settings:
        indexes = [IndexModel([("handle", 1)], name="my_handle", unique=True)]


class Catalog(Document):
    kind: Annotated[str, Indexed()] = ""
    name: str = ""

    class Settings:
        indexes = [IndexModel([("kind", 1), ("name", 1)], name="kind_name")]


class Listing(Catalog):
    extra: int = 0


class PricedListing(Catalog):
    price: int = 0

    class Settings:
        indexes = [IndexModel([("price", 1)], name="price_idx")]


class MergedListing(Catalog):
    class Settings:
        merge_indexes = True


class Product(Document):
    code: Annotated[str, Indexed()] = ""


class Variant(Product):
    size: str = ""


class Report(Document):
    title: str = ""

    class Settings:
        indexes = [IndexModel([("title", 1)], name="by_title")]


class Summary(Report):
    class Settings(Report.Settings):
        use_cache = False


class Asset(Document):
    kind: Annotated[str, Indexed()] = ""
    created: str = ""

    class Settings:
        indexes = [IndexModel([("created", 1)], name="by_created")]


class Device(Asset):
    owner: str = ""

    class Settings:
        indexes = [IndexModel([("owner", 1)], name="by_owner")]


class Laptop(Device):
    status: str = ""

    class Settings:
        merge_indexes = True
        indexes = [IndexModel([("status", 1)], name="by_status")]


class Customer(Document):
    email: str = ""

    class Settings:
        indexes = [IndexModel([("email", 1)], name="by_email")]


class VipCustomer(Customer):
    class Settings:
        merge_indexes = True
        indexes = [IndexModel([("email", 1)], name="by_email", unique=True)]


class Ticket(Document):
    code: Annotated[str, Indexed(unique=True)] | None = None

    class Settings:
        is_root = True


class ExpressTicket(Ticket):
    lane: int = 0


class ShorthandCatalog(Document):
    code: str = ""
    room: str = ""
    starts_at: str = ""
    slug: str = ""
    created: str = ""

    class Settings:
        indexes = [
            "code",
            [("room", 1), ("starts_at", -1)],
            {"created": -1},
            IndexModel([("slug", 1)], name="custom_slug", unique=True),
        ]


async def test_a_settings_entry_wins_over_a_field_mark_on_the_same_keys(
    caplog,
):
    with caplog.at_level(logging.WARNING, logger=LOGGER_FAMILY):
        async with init(Profile):
            state = await index_state(Profile.get_pymongo_collection())

    assert state["handle_1"] == {"key": [("handle", 1)], "unique": True}
    assert [
        (record.levelname, record.getMessage()) for record in caplog.records
    ] == [
        (
            "WARNING",
            "Index on ('handle',) is declared twice with different options, "
            "{} and {'unique': True}; the later one is used.",
        )
    ]


async def test_a_settings_entry_with_another_name_replaces_the_field_mark():
    async with init(RenamedProfile):
        names = await index_names(RenamedProfile.get_pymongo_collection())

    assert names == ["my_handle"]


async def test_a_child_without_settings_uses_the_settings_of_its_parent():
    async with init(Listing):
        names = await index_names(Listing.get_pymongo_collection())

    assert names == ["kind_1", "kind_name"]


async def test_a_child_takes_the_marks_of_the_fields_of_its_parent():
    async with init(Variant):
        names = await index_names(Variant.get_pymongo_collection())

    assert names == ["code_1"]


async def test_a_settings_class_that_inherits_the_settings_of_the_parent_keeps_them():
    async with init(Summary):
        names = await index_names(Summary.get_pymongo_collection())

    assert names == ["by_title"]


async def test_a_child_with_its_own_settings_does_not_get_the_indexes_list_of_its_parent():
    async with init(PricedListing):
        names = await index_names(PricedListing.get_pymongo_collection())

    assert names == ["kind_1", "price_idx"]


async def test_a_child_of_a_root_class_keeps_the_unique_index_of_the_root():
    async with init(Ticket, ExpressTicket):
        await ExpressTicket(code="x", lane=1).insert()
        with pytest.raises(DuplicateKeyError):
            await ExpressTicket(code="x", lane=2).insert()


async def test_merge_indexes_adds_the_indexes_of_the_parent_of_the_page():
    async with init(MergedListing):
        names = await index_names(MergedListing.get_pymongo_collection())

    assert names == ["kind_1", "kind_name"]


async def test_merge_indexes_takes_the_indexes_of_all_the_classes_above():
    async with init(Laptop):
        names = await index_names(Laptop.get_pymongo_collection())

    assert names == ["by_created", "by_owner", "by_status", "kind_1"]


async def test_in_a_merge_the_index_of_the_nearer_class_wins_by_name():
    async with init(VipCustomer):
        state = await index_state(VipCustomer.get_pymongo_collection())

    assert state["by_email"] == {"key": [("email", 1)], "unique": True}
    assert sorted(state) == ["_id_", "by_email"]


async def test_settings_indexes_accepts_v2_shorthand_forms_alongside_index_model():
    async with init(ShorthandCatalog):
        state = await index_state(ShorthandCatalog.get_pymongo_collection())

    assert sorted(state) == [
        "_id_",
        "code_1",
        "created_-1",
        "custom_slug",
        "room_1_starts_at_-1",
    ]
    assert state["code_1"] == {"key": [("code", 1)]}
    assert state["room_1_starts_at_-1"] == {
        "key": [("room", 1), ("starts_at", -1)]
    }
    assert state["created_-1"] == {"key": [("created", -1)]}
    assert state["custom_slug"] == {"key": [("slug", 1)], "unique": True}
