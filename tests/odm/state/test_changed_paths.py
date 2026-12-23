"""`beanie_state.changed_paths(paths)` answers for some fields only, against
the saved state, also for aliases, nested models, extra fields and hooks that
watch a field."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.actions import before_field_change
from beanie.exceptions import StateManagementOffError
from tests.support.database import init

pytestmark = pytest.mark.feature


class AddressPart(BaseModel):
    city: str = "Paris"
    street: str = "Rue 1"


class Profile(Document):
    title: str
    body: str = ""
    memo: str | None = "x"
    address: AddressPart = Field(default_factory=AddressPart)
    nickname: str = Field(default="r", alias="storedNickname")

    class Settings:
        use_state_management = True


class NoteWithoutNulls(Document):
    title: str
    memo: str | None = "x"

    class Settings:
        use_state_management = True
        keep_nulls = False


class PlainNote(Document):
    title: str


class WatchedNote(Document):
    title: str = Field(alias="storedTitle")
    ran: int = 0

    @before_field_change("storedTitle")
    def _count(self) -> None:
        self.ran += 1

    class Settings:
        use_state_management = True


class OpenNote(Document):
    model_config = {"extra": "allow"}

    name: str

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(
        Profile, NoteWithoutNulls, PlainNote, WatchedNote, OpenNote
    ) as database:
        yield database


async def test_reports_only_the_paths_that_changed(database):
    doc = await Profile(title="hello").insert()
    state = doc.beanie_state
    assert state.changed_paths(["title", "address.city"]) == set()

    doc.title = "hello world"
    doc.address.city = "Rome"

    assert state.changed_paths(["title", "address.city", "body"]) == {
        "title",
        "address.city",
    }


async def test_a_nested_in_place_change_is_seen_at_its_own_path(database):
    doc = await Profile(title="hello").insert()

    doc.address.street = "Rue 2"

    assert doc.beanie_state.changed_paths(["address.city"]) == set()
    assert doc.beanie_state.changed_paths(["address.street"]) == {
        "address.street"
    }
    assert doc.beanie_state.changed_paths(["address"]) == {"address"}


async def test_the_answer_uses_the_strings_that_were_passed_in(database):
    doc = await Profile(title="hello").insert()
    doc.nickname = "other"

    assert doc.beanie_state.changed_paths(["nickname"]) == {"nickname"}
    assert doc.beanie_state.changed_paths(["storedNickname"]) == {
        "storedNickname"
    }


async def test_saving_moves_the_baseline(database):
    doc = await Profile(title="hello").insert()
    doc.title = "changed"
    await doc.save()

    assert doc.beanie_state.changed_paths(["title"]) == set()


async def test_a_loaded_document_has_a_baseline(database):
    created = await Profile(title="hello").insert()
    loaded = await Profile.get(created.id)
    assert loaded is not None

    assert loaded.beanie_state.changed_paths(["title"]) == set()
    loaded.title = "other"
    assert loaded.beanie_state.changed_paths(["title"]) == {"title"}


async def test_another_field_turning_none_does_not_make_everything_changed(
    database,
):
    doc = await NoteWithoutNulls(title="hello").insert()

    doc.memo = None

    assert doc.beanie_state.changed_paths(["title"]) == set()
    assert doc.beanie_state.changed_paths(["memo"]) == {"memo"}


def test_a_document_that_was_never_saved_has_no_baseline(database):
    assert Profile(title="hello").beanie_state.changed_paths(["title"]) is None


async def test_without_state_management_changed_paths_says_so(database):
    doc = await PlainNote(title="hello").insert()

    with pytest.raises(StateManagementOffError):
        doc.beanie_state.changed_paths(["title"])


async def test_a_copy_keeps_the_baseline_of_its_source(database):
    doc = await Profile(title="hello").insert()

    copy = doc.model_copy()
    copy.title = "changed in the copy"

    assert copy.beanie_state.changed_paths(["title"]) == {"title"}
    assert doc.beanie_state.changed_paths(["title"]) == set()


async def test_a_dotted_path_is_checked_by_its_first_segment(database):
    doc = await Profile(title="hello").insert()
    doc.address.city = "Rome"
    assert doc.beanie_state.changed_paths(["address.city"]) == {"address.city"}
    assert doc.beanie_state.changed_paths(["address.street"]) == set()


async def test_a_hook_that_watches_an_alias_runs_when_it_changed(database):
    doc = await WatchedNote(storedTitle="a").insert()
    assert doc.ran == 1
    doc.title = "b"
    await doc.save()
    assert doc.ran == 2


async def test_a_model_that_allows_extra_fields_accepts_any_first_segment(
    database,
):
    doc = await OpenNote.model_validate({"name": "a", "note": "x"}).insert()
    doc.note = "y"
    assert doc.beanie_state.changed_paths(["note"]) == {"note"}
