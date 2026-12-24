"""Scenario test for multi-algorithm encrypted fields round-trip and
deterministic equality queries (odm-core.md ODM-28)."""

from typing import Annotated

import pytest

from beanie import Document
from beanie.fields import (
    AesGcm256,
    AesSiv,
    Encrypted,
    Keys,
    MongoExplicit,
    Sensitive,
)
from tests.support.database import init

pytest.importorskip("pymongocrypt")

pytestmark = [pytest.mark.scenario, pytest.mark.crypto]

ROOT = b"S1-ROOT-0123456789abcdefghijklmnop"


class Person(Document):
    name: str
    password: Annotated[str, Encrypted(AesGcm256())]
    card: Annotated[str, Encrypted(AesSiv())]
    note: Annotated[str, Encrypted(MongoExplicit())]


async def test_multi_algorithm_encrypted_fields_round_trip_and_deterministic_query():
    async with init(Person, keys=Keys(root=ROOT)):
        inserted = await Person(
            name="Ann",
            password="p4ss",
            card="4111-1",
            note="n1",
        ).insert()

        raw_row = await Person.find_one(Person.id == inserted.id).raw()
        assert raw_row is not None
        assert isinstance(raw_row["password"], bytes)
        assert isinstance(raw_row["card"], bytes)
        assert isinstance(raw_row["note"], bytes)
        assert b"p4ss" not in raw_row["password"]
        assert b"4111-1" not in raw_row["card"]
        assert b"n1" not in raw_row["note"]

        found = await Person.find_one(Person.card == "4111-1")
        assert found is not None
        assert found.id == inserted.id
        assert isinstance(found.password, Sensitive)
        assert isinstance(found.card, Sensitive)
        assert isinstance(found.note, Sensitive)
        assert found.password.reveal() == "p4ss"
        assert found.card.reveal() == "4111-1"
        assert found.note.reveal() == "n1"
