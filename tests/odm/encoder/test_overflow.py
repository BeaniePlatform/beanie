"""An int over 64 bits makes the driver raise a bare OverflowError while a
document is written. It reaches the user as `OverflowDriverError`: also an
ExternalError and an OverflowError, the original in `__cause__`, no value of
the document in the text."""

import pickle
from collections.abc import AsyncIterator

import pytest

from beanie import Document
from beanie._odm.operators.update.general import Set
from beanie._odm.utils import driver_errors
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, ExternalError
from tests.support.database import init

pytestmark = pytest.mark.feature

BIG = 2**70 + 12345


class Counter(Document):
    big: int = 1


@pytest.fixture
async def stored() -> AsyncIterator[Counter]:
    async with init(Counter):
        yield await Counter(big=1).insert()


async def _insert(document):
    await Counter(big=BIG).insert()


async def _insert_many(document):
    await Counter.insert_many([Counter(big=BIG)])


async def _replace(document):
    document.big = BIG
    await document.replace()


async def _save(document):
    document.big = BIG
    await document.save()


async def _set(document):
    await document.set({Counter.big: BIG})


async def _update_query(document):
    await Counter.find_one(Counter.id == document.id).update(
        Set({Counter.big: BIG})
    )


async def _bulk_writer(document):
    async with BulkWriter() as bulk:
        await Counter.insert_one(Counter(big=BIG), bulk_writer=bulk)


async def _delete_query(document):
    await Counter.find(Counter.big == BIG).delete()


WRITES = [
    _insert,
    _insert_many,
    _replace,
    _save,
    _set,
    _update_query,
    _bulk_writer,
    _delete_query,
]


@pytest.mark.parametrize("write", WRITES, ids=lambda write: write.__name__)
async def test_a_write_of_a_big_int_raises_the_wrapper(stored, write):
    with pytest.raises(driver_errors.OverflowDriverError) as caught:
        await write(stored)
    error = caught.value
    assert isinstance(error, OverflowError)
    assert isinstance(error, ExternalError)
    assert isinstance(error, BeanieError)
    assert type(error.__cause__) is OverflowError
    assert str(BIG) not in str(error)
    assert error.beanie_hint
    assert error.beanie_code == "integer_overflow"


@pytest.mark.parametrize("write", WRITES, ids=lambda write: write.__name__)
async def test_the_wrapper_is_caught_by_its_older_parents(stored, write):
    with pytest.raises(OverflowError):
        await write(stored)
    with pytest.raises(ExternalError):
        await write(stored)
    with pytest.raises(BeanieError):
        await write(stored)


async def test_the_stored_row_is_not_changed_by_the_failed_write(stored):
    with pytest.raises(driver_errors.OverflowDriverError):
        await _save(stored)
    row = await Counter.beanie_model.pymongo_collection().find_one(
        {"_id": stored.id}
    )
    assert row is not None
    assert row["big"] == 1


def test_the_wrapper_has_its_own_entry_and_name():
    assert OverflowError in driver_errors.WRAPPED_DRIVER_CLASSES
    assert (
        driver_errors.wrapped_class(OverflowError)
        is driver_errors.OverflowDriverError
    )
    assert driver_errors.OverflowDriverError.driver_class is OverflowError
    wrapped = driver_errors.wrap(
        OverflowError("MongoDB can only handle up to 8-byte ints")
    )
    assert type(wrapped) is driver_errors.OverflowDriverError
    assert str(wrapped) == "integer overflow"


def test_the_wrapper_is_pickled_with_its_text():
    wrapped = driver_errors.wrap(OverflowError("too big"))
    copy = pickle.loads(pickle.dumps(wrapped))
    assert type(copy) is driver_errors.OverflowDriverError
    assert copy.args == ("integer overflow",)
