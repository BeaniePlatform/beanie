"""What is written to the database: the raw field values. A serializer or a
computed field of the model changes nothing, extra fields and aliases are
stored, a list of links is stored as references."""

from collections.abc import AsyncIterator
from typing import Annotated, Any

import bson
import pydantic
import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    WrapSerializer,
    computed_field,
    field_serializer,
    model_serializer,
)

from beanie import Document
from beanie._odm.state import encode_tree
from beanie._odm.utils.encoder import Encoder
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature

Shouted = Annotated[str, PlainSerializer(lambda value: value.upper())]
Excited = Annotated[
    str, WrapSerializer(lambda value, handler: handler(value) + "!")
]


class ShoutedName(BaseModel):
    name: str

    @field_serializer("name")
    def _shout(self, value: str) -> str:
        return value.upper()


class ReshapedName(BaseModel):
    name: str

    @model_serializer
    def _reshape(self) -> dict:
        return {"reshaped": self.name}


class AnnotatedNames(BaseModel):
    plain: Shouted
    wrapped: Excited


class Pupil(Document):
    name: str
    shouted: ShoutedName
    reshaped: ReshapedName
    annotated: AnnotatedNames
    plain: Shouted
    wrapped: Excited
    shouted_list: list[ShoutedName] = Field(default_factory=list)
    reshaped_by_key: dict[str, ReshapedName] = Field(default_factory=dict)

    @field_serializer("name")
    def _shout_name(self, value: str) -> str:
        return value.upper()

    @computed_field
    @property
    def derived(self) -> str:
        return self.name + "-derived"


class ReshapedPupil(Document):
    name: str

    @model_serializer
    def _reshape(self) -> dict:
        return {"reshaped": self.name}


class Surprised(Document):
    model_config = ConfigDict(extra="allow")

    name: str
    renamed: int = Field(default=1, alias="storedAs")


class Shelf(Document):
    label: str = "shelf"


class Cabinet(Document):
    shelves: list[Link[Shelf]] = []
    label: str = "cabinet"


class Registered(Document):
    first_name: str
    last_name: str

    @computed_field
    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"

    @field_serializer("first_name")
    def _shout_first_name(self, value: str) -> str:
        return value.upper()


class Vault(Document):
    secret: pydantic.SecretBytes


class Plain(Document):
    secret: bytes


@pytest.fixture
async def database() -> AsyncIterator[Any]:
    async with init(
        Pupil,
        ReshapedPupil,
        Surprised,
        Registered,
        Shelf,
        Cabinet,
        Vault,
        Plain,
    ) as database:
        yield database


def a_pupil() -> Pupil:
    return Pupil(
        name="n",
        shouted=ShoutedName(name="a"),
        reshaped=ReshapedName(name="b"),
        annotated=AnnotatedNames(plain="c", wrapped="d"),
        plain="e",
        wrapped="f",
        shouted_list=[ShoutedName(name="g"), ShoutedName(name="h")],
        reshaped_by_key={"k": ReshapedName(name="i")},
    )


def test_stored_values_are_the_raw_field_values(database):
    assert Encoder.dump(a_pupil()) == {
        "name": "n",
        "shouted": {"name": "a"},
        "reshaped": {"name": "b"},
        "annotated": {"plain": "c", "wrapped": "d"},
        "plain": "e",
        "wrapped": "f",
        "shouted_list": [{"name": "g"}, {"name": "h"}],
        "reshaped_by_key": {"k": {"name": "i"}},
    }


def test_document_level_model_serializer_does_not_reshape_the_stored_document(
    database,
):
    assert Encoder.dump(ReshapedPupil(name="x")) == {"name": "x"}


def test_extra_fields_and_aliases_are_stored(database):
    encoded = Encoder.dump(Surprised(name="n", storedAs=5, surprise="boo"))

    assert encoded == {"name": "n", "storedAs": 5, "surprise": "boo"}


def test_computed_fields_and_custom_serializers_are_not_stored(database):
    encoded = Encoder().encode(Registered(first_name="jane", last_name="doe"))
    assert "full_name" not in encoded
    assert encoded["first_name"] == "jane"


def test_a_list_of_links_is_stored_as_references(database):
    shelf = Shelf(id=bson.ObjectId())
    cabinet = Cabinet(shelves=[shelf])
    encoded = Encoder.dump(cabinet)
    assert encoded["shelves"] == [link.to_ref() for link in cabinet.shelves]


def two_outputs(document: Document) -> list[Any]:
    """The dump and the snapshot of one document, as dicts."""
    return [
        Encoder.dump(document),
        encode_tree(document, True).to_dict(),
    ]


def test_secret_bytes_gives_binary_like_bytes_in_all_outputs(database):
    row_id = bson.ObjectId("5eb7cf5a86d9755df3a6c593")
    vault = Vault(id=row_id, secret=pydantic.SecretBytes(b"ab"))
    plain = Plain(id=row_id, secret=b"ab")
    for first, second in zip(
        two_outputs(vault), two_outputs(plain), strict=True
    ):
        assert type(first["secret"]) is bson.Binary
        assert first["secret"] == bson.Binary(b"ab", 0)
        assert first["secret"] == second["secret"]
    assert encode_tree(vault, True).equals(encode_tree(plain, True))


async def test_secret_bytes_is_stored_like_bytes_and_found_by_its_value(
    database,
):
    vault = await Vault(secret=pydantic.SecretBytes(b"ab")).insert()
    plain = await Plain(secret=b"ab").insert()
    row_vault = await Vault.beanie_model.pymongo_collection().find_one(
        {"_id": vault.id}
    )
    row_plain = await Plain.beanie_model.pymongo_collection().find_one(
        {"_id": plain.id}
    )
    assert type(row_vault["secret"]) is bytes
    assert row_vault["secret"] == row_plain["secret"] == b"ab"
    found = await Vault.find({"secret": pydantic.SecretBytes(b"ab")}).to_list()
    assert [document.id for document in found] == [vault.id]
