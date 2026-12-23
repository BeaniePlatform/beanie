"""A class that has a `Field(exclude_if=...)` is refused when it is declared
to Beanie: the encoder neither runs nor honors it, so init says so instead of
writing a field the user wanted left out."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.feature


class SecretPart(BaseModel):
    secret: str = Field("s", exclude_if=lambda value: value == "s")


class PlainPart(BaseModel):
    plain: str = "p"


class OwnRule(Document):
    token: str = Field("t", exclude_if=lambda value: True)


class HoldsRule(Document):
    inner: SecretPart = SecretPart()


class HoldsRuleInList(Document):
    inner: list[SecretPart] = []


class HoldsRuleInDict(Document):
    inner: dict[str, SecretPart] = {}


class HoldsRuleOptional(Document):
    inner: SecretPart | None = None


class Fine(Document):
    inner: PlainPart = PlainPart()


@pytest.mark.parametrize(
    "document_class, field_name",
    [
        (OwnRule, "token"),
        (HoldsRule, "secret"),
        (HoldsRuleInList, "secret"),
        (HoldsRuleInDict, "secret"),
        (HoldsRuleOptional, "secret"),
    ],
)
async def test_init_refuses_a_class_with_exclude_if(
    document_class, field_name
):
    with pytest.raises(ModelError) as caught:
        async with init(document_class):
            pass
    text = str(caught.value)
    assert "exclude_if" in text
    assert field_name in text
    assert document_class.__name__ in text


async def test_a_model_without_exclude_if_still_registers():
    async with init(Fine):
        assert Encoder.dump(Fine()) == {"inner": {"plain": "p"}}


def test_a_plain_model_encoded_directly_is_not_checked_and_its_field_is_written():
    assert Encoder().encode(SecretPart()) == {"secret": "s"}
