"""Scenario tests for the public encryption story and claims in
docs/odm/encryption.md."""

from typing import Annotated

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError, UpdateError
from beanie.fields import (
    AesGcm256,
    AesSiv,
    Encrypted,
    Keys,
    MongoExplicit,
    Sensitive,
)
from beanie.operators import Unset
from beanie.queries import UpdateResponse
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = [pytest.mark.scenario, pytest.mark.crypto]

ROOT = b"E4-ROOT-0123456789abcdefghijklmnop"
PAGE = (REPOSITORY / "docs" / "odm" / "encryption.md").read_text("utf-8")


class Person(Document):
    name: str
    password: Annotated[str, Encrypted(AesGcm256())]
    card: Annotated[str, Encrypted(AesSiv())]
    note: Annotated[str, Encrypted(MongoExplicit())]


class StoredPasswordProjection(BaseModel):
    password: bytes


async def test_the_example_of_the_page_works():
    async with init(Person, keys=Keys(root=ROOT)):
        await Person(
            name="Ann", password="p4ss", card="4111-1", note="n1"
        ).insert()
        ann = await Person.find_one(Person.card == "4111-1")
        assert ann is not None
        assert isinstance(ann.password, Sensitive)
        assert "p4ss" not in repr(ann)
        assert ann.password.reveal() == "p4ss"


async def test_what_does_not_decrypt_returns_the_stored_bytes():
    async with init(Person, keys=Keys(root=ROOT)):
        await Person(
            name="Ann", password="p4ss", card="4111-1", note="n1"
        ).insert()
        projected = (
            await Person.find().project(StoredPasswordProjection).to_list()
        )
        assert isinstance(projected[0].password, bytes)
        assert b"p4ss" not in projected[0].password
        distinct = await Person.get_pymongo_collection().distinct("password")
        assert isinstance(distinct[0], bytes)
        rows = await Person.aggregate(
            [{"$project": {"password": 1}}]
        ).to_list()
        assert isinstance(rows[0]["password"], bytes)
        frame = await Person.find().frame().select("password").to_list()
        assert isinstance(frame[0]["password"], bytes)


async def test_the_refusals_the_page_lists():
    async with init(Person, keys=Keys(root=ROOT)):
        await Person(
            name="Ann", password="p4ss", card="4111-1", note="n1"
        ).insert()
        with pytest.raises(QueryError) as caught:
            await Person.find(Person.password == "p4ss").to_list()
        assert "password" in str(caught.value)
        assert "cannot be searched" in str(caught.value)
        assert "AesSiv" in (caught.value.beanie_hint or "")

        with pytest.raises(QueryError) as caught:
            await Person.find(Person.note == "n1").to_list()
        assert "note" in str(caught.value)
        assert "cannot be searched" in str(caught.value)
        assert "AesSiv" in (caught.value.beanie_hint or "")

        with pytest.raises(QueryError) as caught:
            await Person.find(Person.card > "4").to_list()
        assert "card" in str(caught.value)
        assert "$gt" in str(caught.value)
        assert "equality" in (caught.value.beanie_hint or "")

        ann = await Person.find_one()
        assert ann is not None
        with pytest.raises(UpdateError) as caught:
            await ann.update({"$set": {"password": "x"}})
        assert "password" in str(caught.value)
        assert "plain value" in str(caught.value)
        assert "save()" in (caught.value.beanie_hint or "")


async def test_the_vault_holds_one_key_per_name():
    async with init(Person, keys=Keys(root=ROOT)):
        await Person(
            name="Ann", password="p4ss", card="4111-1", note="n1"
        ).insert()
        vault = Person.get_pymongo_database()["__keyVault"]
        keys = [key async for key in vault.find({})]
        names = sorted(name for key in keys for name in key["keyAltNames"])
        assert names == ["Person.note"]


async def test_unset_is_allowed_on_an_encrypted_field():
    async with init(Person, keys=Keys(root=ROOT)):
        await Person(
            name="Ann", password="p4ss", card="4111-1", note="n1"
        ).insert()
        await Person.find_one().update(
            Unset({Person.note: ""}),
            response_type=UpdateResponse.UPDATE_RESULT,
        )
        row = await Person.get_pymongo_collection().find_one({})
        assert row is not None
        assert "note" not in row


def test_the_page_names_every_marker_and_every_algorithm():
    for word in (
        "AesGcm256",
        "ChaCha20Poly1305",
        "AesGcmSiv",
        "AesSiv",
        "MongoExplicit",
        "MongoAutomatic",
        "MongoQueryable",
        "QueryRange",
        "Search.EQUALITY",
        "beanie[encryption]",
        "Keys(root=",
    ):
        assert word in PAGE, word


def test_the_page_has_the_copy_recipe_for_a_plain_collection():
    for word in (
        "A plain collection cannot become a queryable one",
        "insert_many(batch)",
        "leaves its metadata collections",
        "OldPatient",
    ):
        assert word in PAGE, word


def test_the_page_documents_save_as_supported_and_tested_on_queryable_models():
    assert "untested on a queryable model" not in PAGE
    assert "not tested" not in PAGE
    assert "| insert, `replace()`, `save()` |" in PAGE
    assert (
        "Assign the value to the field and call `replace()` or `save()`"
        in PAGE
    )
    assert "supported and tested on models with queryable fields" in PAGE
