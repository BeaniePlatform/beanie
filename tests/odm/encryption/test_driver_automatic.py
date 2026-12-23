"""Feature tests for driver automatic encryption (`Encrypted(MongoAutomatic())`)."""

import os
from typing import Annotated

import pytest
from pymongo import AsyncMongoClient
from pymongo.encryption_options import AutoEncryptionOpts

import beanie._encryption._prepare as prepare_module
import beanie._encryption._rows as rows
from beanie import Document
from beanie.exceptions import InitError, StateError
from beanie.fields import (
    AesGcm256,
    Encrypted,
    Keys,
    MongoAutomatic,
    MongoExplicit,
    Sensitive,
)
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = [pytest.mark.feature, pytest.mark.crypto]

ROOT = b"E4-ROOT-0123456789abcdefghijklmnop"
KEYS = Keys(root=ROOT)


class VaultedRecord(Document):
    name: str
    secret: Annotated[str, Encrypted(MongoAutomatic())]


class MixedRecord(Document):
    name: str
    secret: Annotated[str, Encrypted(MongoAutomatic())]
    own: Annotated[str, Encrypted(AesGcm256())]


def automatic_client(database_name: str) -> AsyncMongoClient:
    options = AutoEncryptionOpts(
        {"local": {"key": os.urandom(96)}},
        f"{database_name}.__keyVault",
        bypass_query_analysis=True,
    )
    return AsyncMongoClient(server_dsn(), auto_encryption_opts=options)


def test_the_marker_is_a_value_with_a_name():
    assert MongoAutomatic() == MongoAutomatic()
    assert MongoAutomatic() != MongoExplicit()
    assert repr(MongoAutomatic()) == "MongoAutomatic()"
    assert Encrypted(MongoAutomatic()).algorithm.name == "MongoAutomatic"


async def test_a_plain_client_is_refused_with_how_to_build_the_right_one():
    async with scratch_database("enc_auto_plain") as database:
        with pytest.raises(InitError) as caught:
            await init_on(database, VaultedRecord)
        assert "VaultedRecord.secret" in str(caught.value)
        assert "auto_encryption_opts" in (caught.value.beanie_hint or "")


async def test_community_is_refused_with_the_other_ways():
    name = unique_database_name("enc_auto_comm")
    async with automatic_client(name) as client:
        try:
            if await prepare_module.is_enterprise(client[name]):
                pytest.skip("requires a non-Enterprise MongoDB server")
            with pytest.raises(InitError) as caught:
                await init_on(client[name], VaultedRecord)
        finally:
            await client.drop_database(name)
    hint = caught.value.beanie_hint or ""
    assert "Enterprise" in str(caught.value) or "Enterprise" in hint
    assert "AesGcm256" in hint
    assert "MongoExplicit" in hint


def test_automatic_only_model_needs_no_keys_while_mixed_model_requires_keys():
    assert prepare_module.check_models([VaultedRecord], None) == [
        VaultedRecord
    ]
    with pytest.raises(InitError) as caught:
        prepare_module.check_models([MixedRecord], None)
    assert "MixedRecord" in str(caught.value)
    assert "Keys(root=" in (caught.value.beanie_hint or "")
    assert prepare_module.check_models([MixedRecord], KEYS) == [MixedRecord]


def test_beanie_leaves_automatic_values_to_the_driver_and_wraps_in_sensitive():
    row = {"name": "a", "secret": "plain-in-beanie"}
    assert rows.encrypt_row(VaultedRecord, dict(row)) == row
    assert rows.decrypt_row(VaultedRecord, dict(row)) == row
    query = {"secret": "plain-in-beanie"}
    assert rows.encrypt_filter(VaultedRecord, query) == query
    rows.refuse_encrypted_update(VaultedRecord, {"$set": {"secret": "x"}})
    found = VaultedRecord(name="a", secret="s1")
    assert isinstance(found.secret, Sensitive)
    assert found.secret.reveal() == "s1"
    assert "s1" not in repr(found)


def test_only_the_own_field_of_a_mixed_model_is_sealed_by_beanie():
    rows.register(MixedRecord, KEYS, None)
    try:
        sealed = rows.encrypt_row(MixedRecord, {"secret": "d", "own": "o"})
        assert sealed["secret"] == "d"
        assert sealed["own"] != "o"
    finally:
        rows.forget(MixedRecord)


def test_beanie_never_seals_a_value_of_an_automatic_field():
    rows.register(MixedRecord, KEYS, None)
    try:
        place = next(
            p for p in rows.plan_of(MixedRecord).places if p.field == "secret"
        )
        with pytest.raises(StateError) as caught:
            rows.seal_value(MixedRecord, place, "x")
        assert "MongoAutomatic" in str(caught.value)
        assert "auto_encryption_opts" in (caught.value.beanie_hint or "")
    finally:
        rows.forget(MixedRecord)


async def test_a_server_that_cannot_answer_buildinfo_is_an_init_error():
    app_name = unique_app_name()
    name = unique_database_name("enc_auto_buildinfo")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        async with failpoint(
            client,
            data={"failCommands": ["buildInfo"], "errorCode": 13},
        ):
            with pytest.raises(InitError) as caught:
                await prepare_module.is_enterprise(client[name])
        assert "buildInfo" in str(caught.value)
        assert "right" in (caught.value.beanie_hint or "")
