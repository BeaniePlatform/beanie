"""Feature tests for the loud errors of mistyped `ModelAdmin` options."""

from __future__ import annotations

from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import IntrospectionError, ModelAdminError, QueryError
from beanie.platform.admin import ModelAdmin
from beanie.platform.admin._models import ModelCatalog
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Gadget(Document):
    name: str
    price: float

    class Settings:
        name = "gadgets"


@pytest.fixture
async def gadgets(scratch_db: AsyncDatabase[Any]) -> None:
    await init_on(scratch_db, Gadget)


PAIR_HINT = (
    "Write the pair as ('price', 1) for ascending or ('price', -1) for "
    "descending."
)
DIRECTION_HINT = "Use 1 for ascending or -1 for descending: ('price', -1)."


@pytest.mark.parametrize(
    "pair, hint",
    [
        (("price", "up"), DIRECTION_HINT),
        (("price",), PAIR_HINT),
        (("price", 1, 2), PAIR_HINT),
        (("price", 2), DIRECTION_HINT),
        (("price", True), DIRECTION_HINT),
        (("price", 1.0), DIRECTION_HINT),
        ("-", "Write the name after the sign, for example '-price'."),
    ],
    ids=[
        "direction-not-a-number",
        "one-part",
        "three-parts",
        "direction-two",
        "direction-bool",
        "direction-float",
        "sign-only",
    ],
)
@pytest.mark.usefixtures("gadgets")
def test_a_bad_ordering_key_is_an_error_with_the_hint_of_the_sort_reader(
    pair: Any, hint: str
) -> None:
    class GadgetAdmin(ModelAdmin):
        ordering = [pair]

    with pytest.raises(
        ModelAdminError, match=r"GadgetAdmin\.ordering"
    ) as caught:
        ModelCatalog.build([Gadget], {Gadget: GadgetAdmin})
    assert caught.value.beanie_hint == hint
    middle = caught.value.__cause__
    assert middle is not None
    assert isinstance(middle.__cause__, QueryError)


LIST_HINT = (
    "Give each key of ordering on its own: ordering = ['price', '-name']."
)


@pytest.mark.parametrize(
    "item",
    [["price", "-name"], ["price"], []],
    ids=["two-keys", "one-key", "empty"],
)
@pytest.mark.usefixtures("gadgets")
def test_a_list_inside_ordering_is_an_error_with_its_own_hint(
    item: list[str],
) -> None:
    class GadgetAdmin(ModelAdmin):
        ordering = [item]

    with pytest.raises(
        ModelAdminError, match=r"GadgetAdmin\.ordering"
    ) as caught:
        ModelCatalog.build([Gadget], {Gadget: GadgetAdmin})
    assert caught.value.beanie_hint == LIST_HINT


@pytest.mark.usefixtures("gadgets")
def test_a_mistyped_key_of_a_fieldset_is_an_error_with_a_hint() -> None:
    class GadgetAdmin(ModelAdmin):
        fieldsets = [("Main", {"field": ["name"]})]

    with pytest.raises(
        ModelAdminError, match=r"GadgetAdmin\.fieldsets.*'field'"
    ) as caught:
        ModelCatalog.build([Gadget], {Gadget: GadgetAdmin})
    assert caught.value.beanie_hint == (
        'A fieldset is (heading, {"fields": [...]}); name the fields under '
        "the key `fields`."
    )


@pytest.mark.usefixtures("gadgets")
def test_the_directions_one_and_minus_one_are_accepted() -> None:
    class GadgetAdmin(ModelAdmin):
        ordering = [("price", 1), ("name", -1)]
        fieldsets = [("Main", {"fields": ["name", "price"]})]

    view = ModelCatalog.build([Gadget], {Gadget: GadgetAdmin}).view("gadgets")
    assert view is not None
    assert view.ordering == ("price", "-name")
    assert view.fieldsets == (("Main", ("name", "price")),)


class Cup(Document):
    name: str

    class Settings:
        name = "crockery"


class Plate(Document):
    name: str

    class Settings:
        name = "crockery"


def test_two_unrelated_models_on_one_collection_are_refused_at_the_start() -> (
    None
):
    with pytest.raises(IntrospectionError) as caught:
        ModelCatalog.build([Cup, Plate], {Plate: ModelAdmin})
    assert (
        str(caught.value)
        == "more than one model uses the collection 'crockery'"
    )
    assert caught.value.beanie_hint == (
        "Keep one model per collection, or give the second model its own "
        "collection name in Settings."
    )
