"""A document class that still has the removed inner class `Collection` is
refused when the models are set up, with a `ModelError` that names the class,
says the inner class was removed and tells what to write instead. The class
that declares it is named also when it is a base that was not listed."""

import pytest

from beanie import Document
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.contract


class OldProduct(Document):
    name: str = ""

    class Collection:
        name = "old_products"


class NewerProduct(OldProduct):
    price: float = 0


async def test_a_class_with_the_removed_collection_class_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(OldProduct):
            pass

    error = caught.value
    assert error.beanie_code == "model"
    assert "OldProduct" in str(error)
    assert "Collection" in str(error)
    assert "removed" in str(error)
    assert "Settings" in error.beanie_hint


async def test_a_subclass_of_such_a_class_names_the_class_that_declares_it():
    with pytest.raises(ModelError) as caught:
        async with init(NewerProduct):
            pass

    assert "OldProduct" in str(caught.value)
    assert "Settings" in caught.value.beanie_hint
