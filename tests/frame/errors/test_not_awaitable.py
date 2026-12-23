"""`await frame` and `await frame.count()` give a UsageError with a hint that
names `to_list()` and `value()` (docs/frame/errors.md)."""

import pytest

from beanie import Document
from beanie.exceptions import BeanieError, UsageError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameProduct(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(FrameProduct) as database:
        yield database


async def _await(frame):
    return await frame


async def test_awaiting_a_frame_gives_a_hint(database):
    with pytest.raises(UsageError) as error:
        await _await(FrameProduct.find().frame())
    message = str(error.value)
    assert "to_list()" in message
    assert "value()" in message
    assert "not awaitable" in message


async def test_awaiting_frame_count_gives_the_same_hint(database):
    with pytest.raises(UsageError, match="to_list"):
        await _await(FrameProduct.find().frame().count())


def test_the_error_is_a_beanie_error_and_still_a_type_error(database):
    with pytest.raises(UsageError) as error:
        FrameProduct.find().frame().__await__()
    assert isinstance(error.value, BeanieError)
    assert isinstance(error.value, TypeError)


def test_the_message_names_the_model_of_the_frame(database):
    with pytest.raises(UsageError, match="FrameProduct"):
        FrameProduct.find().frame().__await__()


def test_the_error_carries_a_hint(database):
    with pytest.raises(UsageError) as error:
        FrameProduct.find().frame().__await__()
    assert "to_list()" in str(error.value.beanie_hint)
