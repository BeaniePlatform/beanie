"""The copies that `beanie_state.saved_state` and `previous_saved_state` give
are read-only. Every action that would change a dict or a list in them, also
a nested one, raises a `SnapshotChangeError` (a BeanieError with a hint) and
changes nothing. They stay a dict and a list for reading; a plain, changeable
copy is made with `dict(...)`, `copy.copy` or `copy.deepcopy`."""

import copy
import logging
import pickle
import re
from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import BeanieError, SnapshotChangeError
from tests.support.database import init

pytestmark = pytest.mark.unit


class Basket(Document):
    label: str
    inner: dict[str, Any] = {}
    items: list[Any] = []
    rows: list[Any] = []

    class Settings:
        use_state_management = True
        state_management_save_previous = True


@pytest.fixture
async def database():
    async with init(Basket) as database:
        yield database


@pytest.fixture
async def state(database):
    """The state of a stored document that was saved once more, so that both
    `saved_state` and `previous_saved_state` exist."""
    basket = await Basket(
        label="a", inner={"k": 1}, items=[3, 1, 2], rows=[[1]]
    ).insert()
    basket.label = "b"
    await basket.save()
    state = basket.beanie_state
    assert state.saved_state is not None
    assert state.previous_saved_state is not None
    yield state
    del basket


def _inplace_or(target):
    target |= {"x": 1}


def _inplace_add(target):
    target += [1]


def _inplace_mul(target):
    target *= 2


DICT_ACTIONS = [
    lambda d: d.__setitem__("x", 1),
    lambda d: d.__delitem__("label"),
    lambda d: d.update(x=1),
    lambda d: d.pop("label"),
    lambda d: d.popitem(),
    lambda d: d.setdefault("x", 1),
    lambda d: d.clear(),
    _inplace_or,
]

NESTED_DICT_ACTIONS = [
    lambda d: d.__setitem__("x", 1),
    lambda d: d.__delitem__("k"),
    lambda d: d.update(x=1),
    lambda d: d.pop("k"),
    lambda d: d.popitem(),
    lambda d: d.setdefault("x", 1),
    lambda d: d.clear(),
    _inplace_or,
]

LIST_ACTIONS = [
    lambda s: s.__setitem__(0, 9),
    lambda s: s.__delitem__(0),
    lambda s: s.append(9),
    lambda s: s.extend([9]),
    lambda s: s.insert(0, 9),
    lambda s: s.pop(),
    lambda s: s.remove(s[0]),
    lambda s: s.clear(),
    lambda s: s.sort(),
    lambda s: s.reverse(),
    _inplace_add,
    _inplace_mul,
]


@pytest.mark.parametrize("name", ["saved_state", "previous_saved_state"])
@pytest.mark.parametrize("action", range(len(DICT_ACTIONS)))
def test_every_change_of_a_dict_is_refused(state, name, action):
    before = copy.deepcopy(getattr(state, name))
    targets = (
        (getattr(state, name), DICT_ACTIONS[action]),
        (getattr(state, name)["inner"], NESTED_DICT_ACTIONS[action]),
    )
    for target, run in targets:
        with pytest.raises(
            SnapshotChangeError, match=rf"beanie_state\.{re.escape(name)}\b"
        ) as caught:
            run(target)
        assert isinstance(caught.value, BeanieError)
        assert caught.value.beanie_hint
    assert getattr(state, name) == before


@pytest.mark.parametrize("name", ["saved_state", "previous_saved_state"])
@pytest.mark.parametrize("action", LIST_ACTIONS)
def test_every_change_of_a_list_is_refused(state, name, action):
    before = copy.deepcopy(getattr(state, name))
    copy_ = getattr(state, name)
    for target in (copy_["items"], copy_["rows"][0]):
        with pytest.raises(
            SnapshotChangeError, match=rf"beanie_state\.{re.escape(name)}\b"
        ) as caught:
            action(target)
        assert isinstance(caught.value, BeanieError)
        assert caught.value.beanie_hint
    assert getattr(state, name) == before


def test_the_refusal_does_not_log_a_warning(state, caplog):
    saved = state.saved_state
    with (
        caplog.at_level(logging.WARNING, logger="beanie._odm.state"),
        pytest.raises(SnapshotChangeError),
    ):
        saved["x"] = 1
    assert caplog.text == ""


def test_the_copies_are_dicts_and_lists_for_reading(state):
    saved = state.saved_state
    assert isinstance(saved, dict)
    assert isinstance(saved["items"], list)
    assert isinstance(saved["inner"], dict)
    assert saved["items"] == [3, 1, 2]
    assert sorted(saved["items"]) == [1, 2, 3]
    assert saved["inner"] == {"k": 1}
    assert saved["label"] == "b"
    assert len(saved) == 5


@pytest.mark.parametrize(
    "make",
    [
        dict,
        copy.copy,
        copy.deepcopy,
        lambda value: pickle.loads(pickle.dumps(value)),
    ],
)
def test_a_changeable_copy_is_a_plain_dict(state, make):
    saved = state.saved_state
    changeable = make(saved)
    changeable["x"] = 1
    assert type(changeable) is dict
    assert "x" not in saved


@pytest.mark.parametrize(
    "make",
    [list, copy.copy, copy.deepcopy, lambda v: pickle.loads(pickle.dumps(v))],
)
def test_a_changeable_copy_of_a_list_is_a_plain_list(state, make):
    items = state.saved_state["items"]
    changeable = make(items)
    changeable.append(9)
    assert type(changeable) is list
    assert items == [3, 1, 2]


def test_a_deep_copy_holds_plain_nested_values(state):
    changeable = copy.deepcopy(state.saved_state)
    changeable["inner"]["k"] = 2
    changeable["items"].append(4)
    assert type(changeable["inner"]) is dict
    assert type(changeable["items"]) is list
