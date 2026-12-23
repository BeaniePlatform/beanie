"""Every action that changes a read-only copy of the snapshot raises a
SnapshotChangeError that has the place of the document: database,
collection and document_id (names and ids only, never a value)."""

import copy
import gc

import pytest

from beanie import Document
from beanie.exceptions import SnapshotChangeError
from tests.support.database import init

pytestmark = pytest.mark.unit


class Basket(Document):
    tags: list[str] = []
    counts: dict[str, int] = {}

    class Settings:
        use_state_management = True
        state_management_save_previous = True


def _text(what):
    return (
        f"beanie_state.{what} is a copy of the snapshot that Beanie keeps, "
        "and it is read-only: changing it would not change the state of the "
        "document."
    )


HINT = (
    "Use snapshot() to take the current values as the saved state or "
    "rollback() to put the saved values back. For a changeable copy use "
    "dict(...), list(...) or copy.deepcopy(...)."
)

DICT_ACTIONS = {
    "setitem": lambda d: d.__setitem__("a", 1),
    "delitem": lambda d: d.__delitem__("a"),
    "update": lambda d: d.update({"a": 1}),
    "pop": lambda d: d.pop("a", None),
    "popitem": lambda d: d.popitem(),
    "setdefault": lambda d: d.setdefault("a", 1),
    "clear": lambda d: d.clear(),
    "ior": lambda d: d.__ior__({"a": 1}),
}
LIST_ACTIONS = {
    "setitem": lambda x: x.__setitem__(0, "z"),
    "delitem": lambda x: x.__delitem__(0),
    "append": lambda x: x.append("z"),
    "extend": lambda x: x.extend(["z"]),
    "insert": lambda x: x.insert(0, "z"),
    "pop": lambda x: x.pop(),
    "remove": lambda x: x.remove("a"),
    "clear": lambda x: x.clear(),
    "sort": lambda x: x.sort(),
    "reverse": lambda x: x.reverse(),
    "iadd": lambda x: x.__iadd__(["z"]),
    "imul": lambda x: x.__imul__(2),
}


@pytest.fixture
async def throwaway():
    async with init(Basket) as throwaway:
        yield throwaway


@pytest.fixture
async def basket(throwaway):
    basket = await Basket(tags=["a", "b"], counts={"k": 1}).insert()
    basket.tags.append("c")
    await basket.save_changes()
    return basket


def _copy(basket, what, part):
    state = getattr(basket.beanie_state, what)
    return state if part is None else state[part]


def _check(error, basket, throwaway, what):
    assert str(error.value) == _text(what)
    assert error.value.beanie_hint == HINT
    assert error.value.database == throwaway.name
    assert error.value.collection == Basket.get_pymongo_collection().name
    assert error.value.document_id == basket.id
    assert error.value.field is None


@pytest.mark.parametrize("what", ["saved_state", "previous_saved_state"])
@pytest.mark.parametrize("action", DICT_ACTIONS)
def test_every_change_of_a_dict_copy_has_the_place(
    basket, throwaway, what, action
):
    target = _copy(basket, what, None)
    with pytest.raises(SnapshotChangeError) as caught:
        DICT_ACTIONS[action](target)
    _check(caught, basket, throwaway, what)


@pytest.mark.parametrize("what", ["saved_state", "previous_saved_state"])
@pytest.mark.parametrize("action", LIST_ACTIONS)
def test_every_change_of_a_list_copy_has_the_place(
    basket, throwaway, what, action
):
    target = _copy(basket, what, "tags")
    with pytest.raises(SnapshotChangeError) as caught:
        LIST_ACTIONS[action](target)
    _check(caught, basket, throwaway, what)


def test_a_change_of_a_dict_inside_the_copy_has_the_place(basket, throwaway):
    with pytest.raises(SnapshotChangeError) as caught:
        basket.beanie_state.saved_state["counts"]["x"] = 1
    _check(caught, basket, throwaway, "saved_state")


async def test_a_state_copied_alone_has_no_place(throwaway):
    document = await Basket(tags=["a"]).insert()
    state = copy.deepcopy(document.beanie_state)
    del document
    gc.collect()
    with pytest.raises(SnapshotChangeError) as caught:
        state.saved_state["tags"].append("z")
    error = caught.value
    assert str(error) == _text("saved_state")
    assert error.beanie_hint == HINT
    assert (error.database, error.collection, error.document_id) == (
        None,
        None,
        None,
    )
