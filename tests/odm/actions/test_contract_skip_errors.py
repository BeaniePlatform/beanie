"""A skip choice that cannot work is refused with a `QueryError` and a hint,
before any hook runs and before anything is written: a text is not a list (in
2.2.0 `skip_actions="BEFORE"` skipped the before hooks by accident, a
substring test), an item that is neither a direction nor a name is a mistake,
`skip_actions_on` is a member of `SkipActionsOn`, and the two
parameters never go together."""

import pytest

from beanie import Document
from beanie.actions import (
    Before,
    Insert,
    SkipActionsOn,
    after_event,
    before_event,
)
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.contract

calls: list[str] = []

NOT_A_LIST_HINT = (
    "Pass a list of directions and hook names, for example "
    "skip_actions=[Before] or skip_actions=['my_hook']."
)
NOT_A_DIRECTION_HINT = "Pass Before, After or the name of a hook function."
WRONG_MODE_HINT = "Pass SkipActionsOn.OWNER or SkipActionsOn.OWNER_AND_LINKS."
TOGETHER_TEXT = (
    "skip_actions and skip_actions_on cannot go together, use one: "
    "skip_actions lists the directions or hook names to skip on the owner, "
    "skip_actions_on=SkipActionsOn.OWNER skips every action of the owner, "
    "SkipActionsOn.OWNER_AND_LINKS those of the linked documents too"
)
TOGETHER_HINT = "Use only one of them: skip_actions or skip_actions_on."


class Note(Document):
    n: int = 0

    @before_event(Insert)
    def stamp(self):
        calls.append("before")


class Stamped:
    """Hooks of a base class: a class that uses it has them too."""

    @before_event(Insert)
    def stamp_first(self):
        calls.append("stamp_first")


class Letter(Stamped, Document):
    n: int = 0

    @after_event(Insert)
    def note_own(self):
        calls.append("note_own")


class Bare(Document):
    n: int = 0


@pytest.fixture
async def ready():
    async with init(Note, Letter, Bare):
        calls.clear()
        yield


@pytest.mark.parametrize(
    "bad, text, hint",
    [
        (
            "BEFORE",
            "skip_actions must be a list, got 'BEFORE'",
            NOT_A_LIST_HINT,
        ),
        (
            "before",
            "skip_actions must be a list, got 'before'",
            NOT_A_LIST_HINT,
        ),
        (
            ["nope", 5],
            "skip_actions holds 5: only directions (Before, After) and "
            "hook names are allowed",
            NOT_A_DIRECTION_HINT,
        ),
        (
            [5],
            "skip_actions holds 5: only directions (Before, After) and "
            "hook names are allowed",
            NOT_A_DIRECTION_HINT,
        ),
        (
            [None],
            "skip_actions holds None: only directions (Before, After) and "
            "hook names are allowed",
            NOT_A_DIRECTION_HINT,
        ),
    ],
)
async def test_a_wrong_skip_actions_is_a_query_error(ready, bad, text, hint):
    with pytest.raises(QueryError) as caught:
        await Note(n=1).insert(skip_actions=bad)
    assert str(caught.value) == text
    assert caught.value.beanie_hint == hint
    assert caught.value.beanie_code == "query"
    assert calls == []
    assert await Note.count() == 0


@pytest.mark.parametrize("bad", ["owner", "NOPE", "", 3])
async def test_a_wrong_skip_actions_on_is_a_query_error(ready, bad):
    with pytest.raises(QueryError) as caught:
        await Note(n=1).insert(skip_actions_on=bad)
    assert str(caught.value) == (
        "skip_actions_on must be SkipActionsOn.OWNER or "
        f"SkipActionsOn.OWNER_AND_LINKS, got {bad!r}"
    )
    assert caught.value.beanie_hint == WRONG_MODE_HINT
    assert calls == []
    assert await Note.count() == 0


@pytest.mark.parametrize("mode", list(SkipActionsOn))
@pytest.mark.parametrize("listed", [[], [Before], ["stamp"]])
async def test_the_two_skip_parameters_never_go_together(ready, mode, listed):
    with pytest.raises(QueryError) as caught:
        await Note(n=1).insert(skip_actions=listed, skip_actions_on=mode)
    assert str(caught.value) == TOGETHER_TEXT
    assert caught.value.beanie_hint == TOGETHER_HINT
    assert calls == []
    assert await Note.count() == 0


@pytest.mark.parametrize("bad", ["nope", "before", "Stamp", "stamp "])
async def test_a_name_that_is_no_hook_names_the_hooks_of_the_class(ready, bad):
    with pytest.raises(QueryError) as caught:
        await Note(n=1).insert(skip_actions=[bad])
    assert str(caught.value) == (
        f"skip_actions names {bad!r}, which is neither a direction nor a "
        "hook of Note"
    )
    assert caught.value.beanie_hint == (
        "Pass Before, After or the name of a hook of Note: stamp."
    )
    assert caught.value.beanie_code == "query"
    assert calls == []
    assert await Note.count() == 0


async def test_the_hooks_of_a_base_class_are_names_of_the_class(ready):
    with pytest.raises(QueryError) as caught:
        await Letter(n=1).insert(skip_actions=["nope"])
    assert caught.value.beanie_hint == (
        "Pass Before, After or the name of a hook of Letter: "
        "note_own, stamp_first."
    )
    assert calls == []
    await Letter(n=2).insert(skip_actions=["stamp_first"])
    assert calls == ["note_own"]


async def test_a_class_without_hooks_takes_only_directions(ready):
    with pytest.raises(QueryError) as caught:
        await Bare(n=1).insert(skip_actions=["nope"])
    assert str(caught.value) == (
        "skip_actions names 'nope', which is neither a direction nor a hook "
        "of Bare"
    )
    assert caught.value.beanie_hint == (
        "Pass Before or After: Bare has no hooks to name."
    )
    assert await Bare.count() == 0
    await Bare(n=2).insert(skip_actions=[Before])
    assert await Bare.count() == 1


async def test_a_wrong_type_is_named_before_a_wrong_name(ready):
    with pytest.raises(QueryError) as caught:
        await Note(n=1).insert(skip_actions=["nope", 5])
    assert str(caught.value) == (
        "skip_actions holds 5: only directions (Before, After) and "
        "hook names are allowed"
    )
