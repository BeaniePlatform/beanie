"""What `insert_many()` and `insert()` refuse in `skip_actions` and
`skip_actions_on`, with the text and the hint, before anything is written. The rules that decide what is skipped are in
tests/odm/actions/test_skip_on_linked_documents.py."""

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

SEEN: list[str] = []


class Journal(Document):
    entries: int = 0

    @before_event(Insert)
    def note_before(self):
        SEEN.append("before")

    @after_event(Insert)
    def note_after(self):
        SEEN.append("after")


@pytest.fixture
async def database():
    async with init(Journal) as database:
        SEEN.clear()
        yield database
    SEEN.clear()


async def test_both_skip_parameters_together_are_refused_by_insert_many(
    database,
):
    with pytest.raises(QueryError) as caught:
        await Journal.insert_many(
            [Journal(entries=8)],
            skip_actions=[Before],
            skip_actions_on=SkipActionsOn.OWNER,
        )

    assert str(caught.value) == (
        "skip_actions and skip_actions_on cannot go together, use one: "
        "skip_actions lists the directions or hook names to skip on the "
        "owner, skip_actions_on=SkipActionsOn.OWNER skips every action of "
        "the owner, SkipActionsOn.OWNER_AND_LINKS those of the linked "
        "documents too"
    )
    assert caught.value.beanie_hint == (
        "Use only one of them: skip_actions or skip_actions_on."
    )
    assert await Journal.count() == 0
    assert SEEN == []


async def test_both_skip_parameters_together_are_refused_by_insert(database):
    with pytest.raises(QueryError, match="use one"):
        await Journal(entries=8).insert(
            skip_actions=[Before], skip_actions_on=SkipActionsOn.OWNER
        )

    assert await Journal.count() == 0
    assert SEEN == []


@pytest.mark.parametrize("skipped", [[], [Before], ["note_before"]])
@pytest.mark.parametrize("mode", list(SkipActionsOn))
async def test_a_list_of_any_kind_with_a_mode_is_refused(
    database, skipped, mode
):
    with pytest.raises(QueryError, match="use one"):
        await Journal.insert_many(
            [Journal(entries=8)], skip_actions=skipped, skip_actions_on=mode
        )

    assert await Journal.count() == 0


async def test_a_value_that_is_not_a_skip_mode_is_refused(database):
    with pytest.raises(QueryError) as caught:
        await Journal.insert_many(
            [Journal(entries=8)], skip_actions_on="owner"
        )

    assert str(caught.value) == (
        "skip_actions_on must be SkipActionsOn.OWNER or "
        "SkipActionsOn.OWNER_AND_LINKS, got 'owner'"
    )
    assert caught.value.beanie_hint == (
        "Pass SkipActionsOn.OWNER or SkipActionsOn.OWNER_AND_LINKS."
    )
    assert await Journal.count() == 0
    assert SEEN == []


@pytest.mark.parametrize("bad", ["NOPE", 1, True, object()])
async def test_other_values_of_the_mode_are_refused_too(database, bad):
    with pytest.raises(QueryError, match="skip_actions_on"):
        await Journal.insert_many([Journal(entries=8)], skip_actions_on=bad)

    assert SEEN == []


async def test_an_item_that_is_no_direction_or_hook_name_is_refused(database):
    with pytest.raises(QueryError) as caught:
        await Journal.insert_many([Journal(entries=8)], skip_actions=[5])

    assert str(caught.value) == (
        "skip_actions holds 5: only directions (Before, After) and hook "
        "names are allowed"
    )
    assert caught.value.beanie_hint == (
        "Pass Before, After or the name of a hook function."
    )
    assert await Journal.count() == 0
    assert SEEN == []


async def test_the_given_list_is_not_changed(database):
    given = [Before]

    await Journal.insert_many([Journal(entries=1)], skip_actions=given)

    assert given == [Before]
    assert SEEN == ["after"]
