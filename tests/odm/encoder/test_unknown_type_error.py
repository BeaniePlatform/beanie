"""A value of a type the encoder does not know is refused with a `ModelError`
that names the type of the value and never shows the value."""

import pytest

from beanie import Document
from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import BeanieError, ModelError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Opaque:
    pass


class Secret:
    def __repr__(self) -> str:
        return "Secret(token='abc123-do-not-log')"


class Holder(Document):
    thing: object = None

    model_config = {"arbitrary_types_allowed": True}

    class Settings:
        use_state_management = True


def test_the_error_names_the_type_exactly():
    with pytest.raises(
        ModelError, match=r"Cannot encode a value of type Opaque$"
    ):
        Encoder().encode(Opaque())


def test_the_error_names_the_type_and_never_the_value():
    with pytest.raises(ModelError) as error:
        Encoder().encode([Secret()])
    message = str(error.value)
    assert "Secret" in message
    assert "abc123" not in message
    assert "token" not in message
    assert isinstance(error.value, BeanieError)
    assert isinstance(error.value, ValueError)


async def test_a_write_with_state_management_gives_the_same_error():
    async with init(Holder):
        with pytest.raises(ModelError) as error:
            await Holder(thing=Secret()).insert()
    assert "Secret" in str(error.value)
    assert "abc123" not in str(error.value)
