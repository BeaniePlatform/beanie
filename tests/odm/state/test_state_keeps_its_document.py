"""The state keeps its document alive while the state object lives, so a
chain such as `(await Doc.get(id)).beanie_state.is_changed` works with a
document nobody else holds. Documents are still freed without the garbage
collector once the document and its state are no longer used. A state that was
copied or unpickled alone has no document and says so."""

import copy
import gc
import pickle
import weakref
from uuid import UUID

import pytest

from beanie import Document
from beanie.documents import Lifecycle, Origin
from beanie.exceptions import DocumentGoneError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Invoice(Document):
    number: int = 1

    class Settings:
        use_state_management = True


class RevisedInvoice(Document):
    number: int = 1

    class Settings:
        use_state_management = True
        use_revision = True


@pytest.fixture
async def database():
    async with init(Invoice, RevisedInvoice) as database:
        yield database


@pytest.fixture
def no_gc(database):
    gc.collect()
    gc.disable()
    yield
    gc.enable()


async def test_the_state_of_a_loaded_temporary_document_answers(database):
    stored = await Invoice().insert()

    state = (await Invoice.get(stored.id)).beanie_state

    assert state.is_changed is False
    assert state.changes() == {}
    assert state.lifecycle is Lifecycle.STORED
    assert state.origin is Origin.LOADED


async def test_the_revision_of_a_loaded_temporary_document_answers(database):
    stored = await RevisedInvoice().insert()

    revision = (await RevisedInvoice.get(stored.id)).beanie_state.revision_id

    assert isinstance(revision, UUID)


def test_the_state_of_a_built_temporary_document_answers(database):
    state = Invoice(number=3).beanie_state

    assert state.lifecycle is Lifecycle.NEW
    assert state.origin is Origin.BUILT


async def test_the_state_of_a_dropped_document_sees_and_rolls_back_an_edit(
    database,
):
    stored = await Invoice().insert()
    document = await Invoice.get(stored.id)
    document.number = 5
    state = document.beanie_state
    del document

    assert state.changes() == {"number": 5}
    state.rollback()

    assert state.is_changed is False
    assert state.lifecycle is Lifecycle.STORED


async def test_the_state_keeps_its_document_alive(database, no_gc):
    document = await Invoice().insert()
    document.number = 2
    ref = weakref.ref(document)
    state = document.beanie_state
    del document

    assert ref() is not None
    assert state.changes() == {"number": 2}


async def test_the_document_goes_with_its_state_without_the_collector(
    database, no_gc
):
    document = await Invoice().insert()
    ref = weakref.ref(document)
    state = document.beanie_state
    del document, state

    assert ref() is None


async def test_loaded_documents_are_freed_without_the_collector_when_their_states_go(
    database,
    no_gc,
):
    await Invoice().insert()
    loaded = await Invoice.find_all().to_list()
    refs = [weakref.ref(d) for d in loaded]
    states = [d.beanie_state for d in loaded]
    del loaded, states

    assert all(ref() is None for ref in refs)


async def test_a_state_copied_alone_has_no_document(database):
    document = await Invoice().insert()

    clone = copy.deepcopy(document.beanie_state)

    with pytest.raises(DocumentGoneError) as raised:
        _ = clone.is_changed
    assert (
        str(raised.value)
        == "this state was copied or unpickled alone and has no document"
    )
    assert raised.value.beanie_hint == (
        "Use document.beanie_state of the document instead of a copy of its state."
    )
    assert isinstance(raised.value, RuntimeError)


async def test_a_state_unpickled_alone_has_no_document(database):
    document = await Invoice().insert()

    clone = pickle.loads(pickle.dumps(document.beanie_state))

    with pytest.raises(DocumentGoneError):
        _ = clone.is_changed
