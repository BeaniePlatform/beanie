"""Examples of contracts/interface/odm-write-state.md (#944): DocumentState,
the state settings, revision, sync().

`test_ok_*` is a correct behavior, `test_err_*` an error. The body of the
test is copied into the contract (`await fresh(...)` becomes
`init_beanie(...)`).
"""

import pytest

from beanie import Document
from beanie.actions import Save, before_event
from beanie.documents import MergeStrategy
from beanie.exceptions import (
    DocumentNotSavedError,
    RevisionConflictError,
    SnapshotChangeError,
    StateManagementOffError,
    UpdateError,
)


class Product(Document):
    name: str
    price: float = 0
    tags: list[str] = []
    address: dict = {}
    note: str | None = None

    class Settings:
        name = "iface_state_products"
        use_state_management = True


class Versioned(Document):
    name: str
    price: float = 0

    class Settings:
        name = "iface_state_versioned"
        use_revision = True


# ----------------------------------------------------------------- state


async def test_ok_state_nothing_changed_after_insert(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    assert not product.beanie_state.is_changed  # saved = what is in memory
    assert product.beanie_state.changes() == {}


async def test_ok_state_is_changed_and_changes(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    product.price = 2
    assert product.beanie_state.is_changed
    assert product.beanie_state.changes() == {"price": 2}


async def test_ok_state_nested_field_is_named_with_a_dot(fresh):
    await fresh(Product)
    product = await Product(name="a", address={"city": "Oslo"}).insert()
    product.address["city"] = "Bergen"
    assert product.beanie_state.changes() == {"address.city": "Bergen"}


async def test_ok_state_a_list_changes_as_a_whole(fresh):
    await fresh(Product)
    product = await Product(name="a", tags=["x"]).insert()
    product.tags.append("y")
    assert product.beanie_state.changes() == {"tags": ["x", "y"]}


async def test_ok_state_int_and_float_are_different_values(fresh):
    await fresh(Product)
    product = await Product(name="a", price=1.0).insert()
    product.price = 1  # 1 and 1.0 are stored in different forms
    assert product.beanie_state.is_changed


async def test_ok_state_nested_model_dotted_by_default(fresh):
    from pydantic import BaseModel

    class Address(BaseModel):
        city: str
        street: str

    class Shop(Document):
        name: str
        address: Address

        class Settings:
            name = "iface_state_shop"
            use_state_management = True

    await fresh(Shop)
    shop = await Shop(
        name="a", address=Address(city="Oslo", street="x")
    ).insert()
    shop.address.city = "Bergen"
    assert shop.beanie_state.changes() == {"address.city": "Bergen"}


async def test_ok_state_replace_objects_reports_the_whole_object(fresh):
    from pydantic import BaseModel

    class Address(BaseModel):
        city: str
        street: str

    class Shop(Document):
        name: str
        address: Address

        class Settings:
            name = "iface_state_shop2"
            use_state_management = True
            state_management_replace_objects = True

    await fresh(Shop)
    shop = await Shop(
        name="a", address=Address(city="Oslo", street="x")
    ).insert()
    shop.address.city = "Bergen"
    assert shop.beanie_state.changes() == {
        "address": {"city": "Bergen", "street": "x"}
    }  # the whole nested object, not only `city`


async def test_ok_state_rollback(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    product.price = 5
    product.name = "Coffee"
    product.beanie_state.rollback()  # ALL unsaved edits go back
    assert (product.name, product.price) == ("Tea", 1)
    assert not product.beanie_state.is_changed


async def test_ok_state_saved_is_a_read_only_copy(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    saved = product.beanie_state.saved_state
    with pytest.raises(SnapshotChangeError):
        saved["price"] = 99  # the copy is read-only
    assert product.beanie_state.saved_state["price"] == 1
    changeable = dict(saved)
    changeable["price"] = 99  # a plain dict can be changed
    assert product.beanie_state.saved_state["price"] == 1


async def test_ok_state_changed_paths(fresh):
    await fresh(Product)
    product = await Product(name="a", address={"city": "Oslo"}).insert()
    product.address["city"] = "Bergen"
    paths = product.beanie_state.changed_paths(["address.city", "name"])
    assert paths == {"address.city"}  # only the paths that changed


async def test_ok_state_pending_update_is_what_save_changes_sends(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1, note="n").insert()
    product.price = 2
    assert product.beanie_state.has_pending_write
    assert product.beanie_state.changes() == {"price": 2}
    await product.save_changes()
    assert not product.beanie_state.has_pending_write
    stored = await Product.get(product.id)
    assert (stored.price, stored.name, stored.note) == (2, "Tea", "n")


async def test_ok_state_pending_update_none_when_unchanged(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    assert not product.beanie_state.has_pending_write
    assert product.beanie_state.changes() == {}


async def test_ok_state_snapshot_takes_the_current_values(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    product.price = 7
    product.beanie_state.snapshot()  # the new saved state, nothing written
    assert not product.beanie_state.is_changed
    assert (await Product.get(product.id)).price == 1  # the row is the same


async def test_ok_state_save_previous(fresh):
    class Tracked(Document):
        name: str
        price: float = 0

        class Settings:
            name = "iface_state_tracked"
            use_state_management = True
            state_management_save_previous = True

    await fresh(Tracked)
    doc = await Tracked(name="a", price=1).insert()
    doc.price = 2
    await doc.save()
    assert (
        doc.beanie_state.previous_saved_state["price"] == 1
    )  # the one before
    assert doc.beanie_state.previous_changes() == {"price": 2}


async def test_ok_state_a_save_without_changes_keeps_the_previous_snapshot(
    fresh,
):
    class Tracked(Document):
        name: str
        price: float = 0

        class Settings:
            name = "iface_state_tracked3"
            use_state_management = True
            state_management_save_previous = True

    await fresh(Tracked)
    doc = await Tracked(name="a", price=1).insert()
    doc.price = 2
    await doc.save()
    first = doc.beanie_state.previous_changes()
    await doc.save()  # nothing to write
    second = doc.beanie_state.previous_changes()
    assert first == {"price": 2}
    assert second == first  # the past state did not move


async def test_ok_state_has_changed_compares_the_last_two_saves(fresh):
    class Tracked(Document):
        name: str
        price: float = 0

        class Settings:
            name = "iface_state_tracked2"
            use_state_management = True
            state_management_save_previous = True

    await fresh(Tracked)
    doc = await Tracked(name="a", price=1).insert()
    doc.price = 2
    await doc.save()
    assert doc.beanie_state.has_changed  # the last save changed something
    await doc.save()  # nothing to write: the snapshots stay
    assert doc.beanie_state.has_changed


async def test_err_state_has_changed_needs_save_previous(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    with pytest.raises(StateManagementOffError, match="save_previous"):
        product.beanie_state.has_changed  # the previous state is not kept


async def test_ok_state_after_load_there_is_a_saved_state(fresh):
    await fresh(Product)
    stored = await Product(name="Tea").insert()
    loaded = await Product.get(stored.id)
    loaded.price = 3
    assert loaded.beanie_state.changes() == {"price": 3}


async def test_ok_state_hook_change_is_a_change_after_the_write(fresh):
    class Stamped(Document):
        name: str
        stamp: int = 0

        class Settings:
            name = "iface_state_stamped"
            use_state_management = True

        @before_event(Save)
        def put_stamp(self):
            self.stamp = 1

    await fresh(Stamped)
    doc = await Stamped(name="a").save()
    assert not doc.beanie_state.is_changed  # hook ran before the write


async def test_err_state_management_is_off(fresh):
    await fresh(Versioned)
    doc = await Versioned(name="a").insert()
    with pytest.raises(StateManagementOffError):
        _ = doc.beanie_state.saved_state  # no state is kept
    doc.price = 5
    with pytest.raises(StateManagementOffError):
        await doc.save_changes()


# --------------------------------------------------------------- revision


async def test_ok_revision_id_is_set_and_changes(fresh):
    await fresh(Versioned)
    doc = await Versioned(name="a").insert()
    first = doc.beanie_state.revision_id
    assert first is not None
    doc.price = 1
    await doc.save()
    assert doc.beanie_state.revision_id != first  # every write makes a new one


async def test_ok_revision_loaded_copy_has_the_stored_one(fresh):
    await fresh(Versioned)
    doc = await Versioned(name="a").insert()
    loaded = await Versioned.get(doc.id)
    assert loaded.beanie_state.revision_id == doc.beanie_state.revision_id


async def test_ok_revision_ignore_revision_overwrites(fresh):
    await fresh(Versioned)
    first = await Versioned(name="a").insert()
    second = await Versioned.get(first.id)
    first.price = 1
    await first.save()
    second.price = 2
    await second.save(ignore_revision=True)
    assert (await Versioned.get(first.id)).price == 2


async def test_ok_revision_delete_does_not_check_it(fresh):
    await fresh(Versioned)
    first = await Versioned(name="a").insert()
    second = await Versioned.get(first.id)
    first.price = 1
    await first.save()
    result = await second.delete()  # an old copy may still delete the row
    assert result.deleted_count == 1


async def test_ok_revision_query_update_does_not_check_but_changes_it(fresh):
    await fresh(Versioned)
    doc = await Versioned(name="a").insert()
    before = doc.beanie_state.revision_id
    await Versioned.find_all().update({"$set": {"price": 5}})
    row = await Versioned.get_pymongo_collection().find_one({"_id": doc.id})
    assert row["price"] == 5
    fresh = await Versioned.get(doc.id)
    assert fresh.beanie_state.revision_id != before  # decision 51 A


async def test_err_revision_stale_copy(fresh):
    await fresh(Versioned)
    first = await Versioned(name="a").insert()
    second = await Versioned.get(first.id)
    first.price = 1
    await first.save()
    second.price = 2
    with pytest.raises(RevisionConflictError):
        await second.save()
    assert (await Versioned.get(first.id)).price == 1


# ------------------------------------------------------------------ sync()


async def test_ok_sync_remote_takes_the_stored_values(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    await Product.get_pymongo_collection().update_one(
        {"_id": product.id}, {"$set": {"price": 5}}
    )  # someone else changes the row
    product.name = "Local"  # an unsaved local change
    await product.refresh()  # the default strategy is remote
    assert (product.name, product.price) == ("Tea", 5)  # local change lost
    assert not product.beanie_state.is_changed


async def test_ok_sync_local_keeps_unsaved_changes_on_top(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    await Product.get_pymongo_collection().update_one(
        {"_id": product.id}, {"$set": {"price": 5}}
    )
    product.name = "Local"
    await product.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert (product.name, product.price) == ("Local", 5)
    assert product.beanie_state.changes() == {"name": "Local"}


async def test_ok_sync_runs_no_hooks_and_writes_nothing(fresh):
    seen = []

    class Hooked(Document):
        name: str

        class Settings:
            name = "iface_state_sync_hooked"

        @before_event(Save)
        def on_save(self):
            seen.append("save")

    await fresh(Hooked)
    doc = await Hooked(name="a").insert()
    await doc.refresh()
    assert seen == []  # no hook ran


async def test_err_sync_without_an_id(fresh):
    await fresh(Product)
    with pytest.raises(DocumentNotSavedError):
        await Product(name="a").refresh()


async def test_err_sync_local_without_state_management(fresh):
    await fresh(Versioned)
    doc = await Versioned(name="a").insert()
    with pytest.raises(StateManagementOffError):
        await doc.refresh(merge_strategy=MergeStrategy.LOCAL)


async def test_err_sync_wrong_strategy(fresh):
    await fresh(Product)
    product = await Product(name="a").insert()
    with pytest.raises(UpdateError):
        await product.refresh(merge_strategy="theirs")
