"""`before_field_change("title")` marks a hook that runs before the writes of a
whole document (insert, replace, save, save_changes) only when one of the
watched fields changed since the last save or load. A field is named by its
Python name or its alias, a change inside a nested value counts for its field,
the hook of a new document runs (no baseline yet), a hook change goes out with
the same write, an async hook works, and a skip by name or by owner silences
it. A watched name that is no field fails at init; without state management
there is no baseline, so the hook runs on every write and init warns."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.actions import (
    Save,
    SkipActionsOn,
    before_event,
    before_field_change,
)
from beanie.exceptions import ChangeTrackingWarning, ModelError
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Address(BaseModel):
    city: str = "Paris"
    street: str = "Rue 1"


class Page(Document):
    title: str
    body: str = ""
    title_length: int = 0
    address: Address = Field(default_factory=Address)
    renamed: str = Field(default="r", alias="storedRenamed")

    @before_field_change("title")
    async def refresh_title_length(self):
        CALLS.append("title")
        self.title_length = len(self.title)

    @before_field_change("address")
    def note_address_change(self):
        CALLS.append("address")

    @before_field_change("renamed")
    def note_renamed_change(self):
        CALLS.append("renamed")

    @before_field_change("storedRenamed")
    def note_alias_change(self):
        CALLS.append("alias")

    class Settings:
        use_state_management = True


class PageWithoutState(Document):
    title: str
    title_length: int = 0

    @before_field_change("title")
    def refresh_title_length(self):
        CALLS.append("title")
        self.title_length = len(self.title)


class Invoice(Document):
    amount: int = 0
    other: int = 0
    touched: bool = False

    @before_field_change("amount")
    def mark(self):
        CALLS.append("mark")
        self.touched = True

    class Settings:
        use_state_management = True


class Ledger(Document):
    amount: int = 0
    touched: bool = False

    @before_event(Save)
    def raise_the_amount(self):
        CALLS.append("raise")
        self.amount += 1

    @before_field_change("amount")
    def mark(self):
        CALLS.append("mark")
        self.touched = True

    class Settings:
        use_state_management = True


class AsyncInvoice(Document):
    amount: int = 0
    touched: bool = False

    @before_field_change("amount")
    async def mark(self):
        CALLS.append("async mark")
        self.touched = True

    class Settings:
        use_state_management = True


@pytest.fixture
async def ready():
    async with init(Page, Invoice, Ledger, AsyncInvoice):
        CALLS.clear()
        yield


@pytest.fixture
async def stateless():
    """`PageWithoutState` bound to a database; init warns about it, the
    warnings of init are kept for the test that reads them."""
    with pytest.warns(ChangeTrackingWarning) as warned:
        database = await init(PageWithoutState)
    CALLS.clear()
    yield warned
    await database.close()


async def test_insert_fires_and_the_hook_can_set_a_derived_field(ready):
    page = Page(title="hello")
    await page.insert()
    assert "title" in CALLS
    stored = await Page.get(page.id)
    assert stored is not None
    assert stored.title_length == 5


async def test_save_fires_only_when_the_watched_field_changed(ready):
    page = await Page(title="hello").insert()
    CALLS.clear()
    page.body = "something unrelated"
    await page.save()
    assert CALLS == []
    page.title = "hello world"
    await page.save()
    assert CALLS == ["title"]
    stored = await Page.get(page.id)
    assert stored is not None
    assert stored.title_length == 11


async def test_save_changes_persists_what_the_hook_derived(ready):
    page = await Page(title="hello").insert()
    CALLS.clear()
    page.title = "hi"
    await page.save_changes()
    assert CALLS == ["title"]
    stored = await Page.get(page.id)
    assert stored is not None
    assert stored.title_length == 2


async def test_save_changes_without_a_watched_change_does_not_fire(ready):
    page = await Page(title="hello").insert()
    CALLS.clear()
    page.body = "x"
    await page.save_changes()
    assert CALLS == []


async def test_replace_fires_only_when_the_watched_field_changed(ready):
    page = await Page(title="hello").insert()
    CALLS.clear()
    await page.replace()
    assert CALLS == []
    page.title = "changed"
    await page.replace()
    assert CALLS == ["title"]


async def test_a_nested_change_fires_the_hook_of_the_parent_field(ready):
    page = await Page(title="hello").insert()
    CALLS.clear()
    page.address.city = "Rome"
    await page.save()
    assert CALLS == ["address"]


async def test_a_field_is_named_by_its_python_name_or_its_alias(ready):
    page = await Page(title="hello").insert()
    CALLS.clear()
    page.renamed = "other"
    await page.save()
    assert sorted(CALLS) == ["alias", "renamed"]


async def test_a_document_loaded_from_the_database_has_a_baseline(ready):
    created = await Page(title="hello").insert()
    CALLS.clear()
    loaded = await Page.get(created.id)
    assert loaded is not None
    await loaded.save()
    assert CALLS == []
    loaded.title = "new"
    await loaded.save()
    assert CALLS == ["title"]


async def test_a_new_document_has_no_baseline_so_it_runs(ready):
    await Invoice().insert()
    assert CALLS == ["mark"]


async def test_a_watched_change_runs_it_and_the_hook_change_is_written(ready):
    stored = await Invoice().insert()
    CALLS.clear()
    loaded = await Invoice.get(stored.id)
    loaded.amount = 3
    await loaded.save_changes()
    assert CALLS == ["mark"]
    row = await Invoice.get(stored.id)
    assert (row.amount, row.touched) == (3, True)


async def test_a_loaded_document_without_a_watched_change_does_not_run_it(
    ready,
):
    stored = await Invoice().insert()
    # the hook ran on the insert (no baseline yet): start from a clean row
    await Invoice.get_pymongo_collection().update_one(
        {"_id": stored.id}, {"$set": {"touched": False}}
    )
    CALLS.clear()
    loaded = await Invoice.get(stored.id)
    loaded.other = 5
    await loaded.save_changes()
    assert CALLS == []
    assert (await Invoice.get(stored.id)).touched is False


async def test_it_runs_on_save_and_replace_too(ready):
    stored = await Invoice().insert()
    CALLS.clear()
    loaded = await Invoice.get(stored.id)
    loaded.amount = 4
    await loaded.save()
    assert CALLS == ["mark"]
    loaded.amount = 5
    await loaded.replace()
    assert CALLS == ["mark", "mark"]


async def test_an_async_hook_runs_only_on_a_watched_change(ready):
    stored = await AsyncInvoice().insert()
    CALLS.clear()
    loaded = await AsyncInvoice.get(stored.id)
    loaded.touched = True
    await loaded.save_changes()
    assert CALLS == []
    loaded.amount = 1
    await loaded.save_changes()
    assert CALLS == ["async mark"]


async def test_it_looks_at_the_field_when_it_is_its_turn_not_before_the_hooks(
    ready,
):
    stored = await Ledger().insert()
    CALLS.clear()
    loaded = await Ledger.get(stored.id)
    await loaded.save()
    # the hook before it raised the amount, so the watched field changed
    assert CALLS == ["raise", "mark"]
    assert (await Ledger.get(stored.id)).touched is True


async def test_a_field_that_is_not_watched_never_runs_the_hook(ready):
    page = await Page(title="hello").insert()
    CALLS.clear()
    loaded = await Page.get(page.id)
    loaded.body = "x"
    loaded.title_length = 9
    await loaded.save_changes()
    assert CALLS == []


async def test_without_state_management_it_fires_on_every_write(stateless):
    # no baseline to compare with: safe, if sometimes needless (init warns)
    page = await PageWithoutState(title="hello").insert()
    CALLS.clear()
    await page.save()
    await page.replace()
    assert CALLS == ["title", "title"]


async def test_skip_actions_can_silence_a_hook_by_name(ready):
    page = await Page(title="hello").insert()
    CALLS.clear()
    page.title = "changed"
    await page.save(skip_actions=["refresh_title_length"])
    assert "title" not in CALLS


async def test_a_skip_by_name_or_by_owner_skips_it(ready):
    stored = await Invoice().insert()
    CALLS.clear()
    loaded = await Invoice.get(stored.id)
    loaded.amount = 7
    await loaded.save_changes(skip_actions=["mark"])
    assert CALLS == []
    loaded.amount = 8
    await loaded.save_changes(skip_actions_on=SkipActionsOn.OWNER)
    assert CALLS == []


async def test_watching_an_unknown_field_fails_at_init():
    class TypoPage(Document):
        title: str

        @before_field_change("titel")
        def refresh(self): ...

    with pytest.raises(ModelError) as caught:
        async with init(TypoPage):
            pass
    assert str(caught.value) == (
        "TypoPage: refresh (@before_field_change) names unknown field(s) "
        "['titel']"
    )
    assert caught.value.beanie_hint == "Use names of fields of the model."


def test_init_warns_when_the_hook_cannot_tell_what_changed(stateless):
    assert str(stateless[0].message) == (
        "PageWithoutState.refresh_title_length (@before_field_change) cannot "
        "tell what changed because use_state_management is off, so it runs "
        "on every write. Turn state management on to run it only when a "
        "watched field changed."
    )
