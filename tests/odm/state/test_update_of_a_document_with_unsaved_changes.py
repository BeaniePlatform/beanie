"""update() refreshes the object from the row, so an edit that was not saved
would be lost: a document with unsaved changes is refused with a hint. The
cases that stay as they are (a clean document, a model without state
management, a queued update) work as before."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import UsageError
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Cart(Document):
    quantity: int = 1
    discount: int = 0

    class Settings:
        use_state_management = True


class PlainCart(Document):
    quantity: int = 1
    discount: int = 0


@pytest.fixture
async def database():
    async with init(Cart, PlainCart) as database:
        yield database


async def test_a_dirty_document_is_refused_with_a_hint_and_keeps_its_edit(
    database,
):
    cart = await Cart().insert()
    cart.quantity = 50
    with pytest.raises(UsageError, match="unsaved changes") as caught:
        await cart.update(Set({Cart.discount: 2}))
    assert "save_changes()" in (caught.value.beanie_hint or "")
    assert cart.quantity == 50
    assert (await Cart.get(cart.id)).discount == 0


async def test_a_queued_update_of_a_dirty_document_is_refused_too(database):
    # the writer would take the saved state from the dirty object
    cart = await Cart().insert()
    cart.quantity = 50
    async with BulkWriter() as writer:
        with pytest.raises(UsageError, match="unsaved changes"):
            await cart.update(Set({Cart.discount: 2}), bulk_writer=writer)
    assert (await Cart.get(cart.id)).discount == 0
    assert cart.beanie_state.is_changed


async def test_after_save_changes_the_update_works(database):
    cart = await Cart().insert()
    cart.quantity = 50
    await cart.save_changes()
    await cart.update(Set({Cart.discount: 2}))
    assert (cart.quantity, cart.discount) == (50, 2)


async def test_a_clean_document_updates_as_before(database):
    cart = await Cart().insert()
    await cart.update(Set({Cart.discount: 2}))
    assert (cart.quantity, cart.discount) == (1, 2)


async def test_a_model_without_state_management_is_not_checked(database):
    plain = await PlainCart().insert()
    plain.quantity = 50
    await plain.update(Set({PlainCart.discount: 2}))
    assert (plain.quantity, plain.discount) == (1, 2)


async def test_an_update_queued_for_a_clean_document_works(database):
    cart = await Cart().insert()
    async with BulkWriter() as writer:
        await cart.update(Set({Cart.discount: 2}), bulk_writer=writer)
    assert (await Cart.get(cart.id)).discount == 2
