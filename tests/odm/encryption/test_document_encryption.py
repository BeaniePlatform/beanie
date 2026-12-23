"""Feature tests for Document encryption with the own backend."""

from decimal import Decimal
from typing import Annotated

import bson
import pytest
from bson import Binary
from pydantic import BaseModel

import beanie._encryption._rows as rows
from beanie import Document
from beanie._encryption import header_of
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    InitError,
    ModelError,
    QueryError,
    StateError,
    StoredDataError,
    UpdateError,
)
from beanie.fields import (
    AesGcm256,
    AesGcmSiv,
    AesSiv,
    ChaCha20Poly1305,
    Encrypted,
    Keys,
    Sensitive,
)
from beanie.operators import In, NotIn, Set
from tests.support.database import init, init_on, scratch_database

pytestmark = [pytest.mark.feature, pytest.mark.crypto]

ROOT = b"E4-ROOT-0123456789abcdefghijklmnop"
KEYS = Keys(root=ROOT)


class Person(Document):
    name: str
    password: Annotated[str, Encrypted(AesGcm256())]
    card: Annotated[str, Encrypted(AesSiv())]
    token: Annotated[str, Encrypted(ChaCha20Poly1305(), key="tokens")]
    age: Annotated[int, Encrypted(AesGcmSiv())] | None = None


class PricedItem(Document):
    title: str
    price: Annotated[Decimal, Encrypted(AesGcm256())]


class SecretParent(Document):
    secret: Annotated[str, Encrypted(AesSiv())]

    class Settings:
        is_root = True


class SecretChild(SecretParent):
    extra: str = ""


class TrackedRecord(Document):
    name: str
    secret: Annotated[str, Encrypted(AesGcm256())]

    class Settings:
        use_state_management = True


def make_person(name: str = "ann", **more) -> Person:
    values = {
        "name": name,
        "password": "p4ss-" + name,
        "card": "4111-" + name,
        "token": "tok-" + name,
        "age": 40,
    }
    values.update(more)
    return Person(**values)


async def raw_person(**find):
    return await Person.get_pymongo_collection().find_one(find)


def contains(value, text: str) -> bool:
    return (
        text.encode() in bson.encode({"v": value})
        if not isinstance(value, bytes | Binary)
        else text.encode() in bytes(value)
    )


async def test_the_rows_hold_envelopes_and_never_the_plain_value():
    async with init(Person, keys=KEYS):
        await make_person().insert()
        row = await raw_person()
        assert row is not None
        for field, plain in (
            ("password", "p4ss-ann"),
            ("card", "4111-ann"),
            ("token", "tok-ann"),
            ("age", "40"),
        ):
            assert isinstance(row[field], bytes | Binary), field
            assert not contains(row[field], plain), field
        assert row["name"] == "ann"
        assert header_of(bytes(row["token"])).key_name == "tokens"
        assert header_of(bytes(row["password"])).key_name == "Person.password"
        assert header_of(bytes(row["card"])).algorithm.name == "AesSiv"


async def test_a_read_gives_wrapped_values():
    async with init(Person, keys=KEYS):
        made = await make_person().insert()
        found = await Person.get(made.id)
        assert found is not None
        assert type(found.password) is Sensitive
        assert found.password.reveal() == "p4ss-ann"
        assert found.card.reveal() == "4111-ann"
        assert found.token.reveal() == "tok-ann"
        assert found.age.reveal() == 40
        assert "p4ss" not in repr(found)
        again = await Person.find_one(Person.name == "ann")
        assert again is not None
        assert again.password.reveal() == "p4ss-ann"


async def test_a_none_stays_none():
    async with init(Person, keys=KEYS):
        made = await make_person(age=None).insert()
        row = await raw_person()
        assert row is not None
        assert row["age"] is None
        found = await Person.get(made.id)
        assert found is not None
        assert found.age is None


async def test_save_and_replace_encrypt_again():
    async with init(Person, keys=KEYS):
        made = await make_person().insert()
        made.password = "changed"
        await made.save()
        found = await Person.get(made.id)
        assert found is not None
        assert found.password.reveal() == "changed"
        row = await raw_person()
        assert row is not None
        assert not contains(row["password"], "changed")

        found.password = Sensitive("replaced-pass")
        await found.replace()
        again = await Person.get(made.id)
        assert again is not None
        assert again.password.reveal() == "replaced-pass"
        row = await raw_person()
        assert row is not None
        assert not contains(row["password"], "replaced-pass")


async def test_decimal_is_written_and_read_back():
    async with init(PricedItem, keys=KEYS):
        saved = await PricedItem(
            title="widget", price=Decimal("12.50")
        ).insert()
        found = await PricedItem.get(saved.id)
        assert found is not None
        assert type(found.price) is Sensitive
        assert found.price.reveal() == Decimal("12.50")


async def test_insert_many_and_a_list_read():
    async with init(Person, keys=KEYS):
        await Person.insert_many(
            [make_person("a"), make_person("b"), make_person("c")]
        )
        found = await Person.find().sort("name").to_list()
        assert [p.card.reveal() for p in found] == [
            "4111-a",
            "4111-b",
            "4111-c",
        ]


async def test_the_random_algorithms_differ_and_aes_siv_does_not():
    async with init(Person, keys=KEYS):
        await make_person("a", card="same", password="same").insert()
        await make_person("b", card="same", password="same").insert()
        stored = await (
            Person.get_pymongo_collection().find().sort("name").to_list()
        )
        assert stored[0]["card"] == stored[1]["card"]
        assert stored[0]["password"] != stored[1]["password"]


async def test_equality_works_on_an_aes_siv_field_only():
    async with init(Person, keys=KEYS):
        await Person.insert_many([make_person("a"), make_person("b")])
        found = await Person.find(Person.card == "4111-b").to_list()
        assert [p.name for p in found] == ["b"]
        assert await Person.find(Person.card == "nope").to_list() == []
        ne = await Person.find(Person.card != "4111-b").to_list()
        assert [p.name for p in ne] == ["a"]
        both = await Person.find(In(Person.card, ["4111-a", "4111-b"])).count()
        assert both == 2
        none = await Person.find(NotIn(Person.card, ["4111-a"])).to_list()
        assert [p.name for p in none] == ["b"]
        one = await Person.find_one(Person.card == "4111-a")
        assert one is not None
        assert one.name == "a"
        nested = await Person.find(
            (Person.card == "4111-a") | (Person.name == "b")
        ).count()
        assert nested == 2


async def test_a_search_on_a_random_field_is_refused_with_the_field():
    async with init(Person, keys=KEYS):
        await make_person().insert()
        with pytest.raises(QueryError) as caught:
            await Person.find(Person.password == "p4ss-ann").to_list()
        assert "password" in str(caught.value)
        assert "cannot be searched" in str(caught.value)
        assert "AesSiv" in (caught.value.beanie_hint or "")


async def test_other_operators_on_an_aes_siv_field_are_refused():
    async with init(Person, keys=KEYS):
        await make_person().insert()
        for criterion in (
            Person.card > "a",
            Person.card < "z",
            {"card": {"$regex": "4111"}},
        ):
            with pytest.raises(QueryError) as caught:
                await Person.find(criterion).to_list()
            message = str(caught.value)
            assert "card" in message
            assert "==" in message or "equal" in message
            assert "equality" in (caught.value.beanie_hint or "")


async def test_an_update_operator_on_an_encrypted_field_is_refused():
    async with init(Person, keys=KEYS):
        await make_person().insert()
        with pytest.raises(UpdateError) as caught:
            await Person.find_one(Person.name == "ann").update(
                Set({Person.password: "x"})
            )
        assert "password" in str(caught.value)
        assert "plain value" in str(caught.value)
        assert "save()" in (caught.value.beanie_hint or "")
        await Person.find_one(Person.name == "ann").update(
            Set({Person.name: "z"})
        )
        assert (await Person.find_one(Person.name == "z")) is not None


async def test_a_plain_value_in_an_encrypted_field_is_not_returned():
    async with init(Person, keys=KEYS):
        made = await make_person().insert()
        await Person.get_pymongo_collection().update_one(
            {"_id": made.id}, {"$set": {"password": "plain"}}
        )
        with pytest.raises(StoredDataError) as caught:
            await Person.get(made.id)
        assert "password" in str(caught.value)
        assert "without encryption" in str(caught.value)
        assert "plain" not in str(caught.value)
        assert "writing the document again" in (caught.value.beanie_hint or "")


async def test_a_value_moved_to_another_field_does_not_open():
    async with init(Person, keys=KEYS):
        made = await make_person().insert()
        row = await raw_person()
        assert row is not None
        await Person.get_pymongo_collection().update_one(
            {"_id": made.id}, {"$set": {"password": row["card"]}}
        )
        with pytest.raises(StoredDataError) as caught:
            await Person.get(made.id)
        assert "Person.password" in str(caught.value)
        assert "AesSiv" in str(caught.value)
        assert "AesGcm256" in str(caught.value)
        assert "Change the algorithm back" in (caught.value.beanie_hint or "")


async def test_init_needs_keys_when_a_model_has_an_encrypted_field():
    async with scratch_database() as database:
        with pytest.raises(InitError) as caught:
            await init_on(database, Person)
        assert "Person" in str(caught.value)
        assert "keys" in str(caught.value)
        assert "Keys(root=" in (caught.value.beanie_hint or "")


async def test_init_refuses_an_encrypted_field_below_the_top_level():
    class InnerSecretPart(BaseModel):
        secret: Annotated[str, Encrypted(AesGcm256())]

    class OuterHolder(Document):
        inner: InnerSecretPart

    async with scratch_database() as database:
        with pytest.raises(ModelError) as caught:
            await init_on(database, OuterHolder, keys=KEYS)
        assert "inner.secret" in str(caught.value)
        assert "below the top level" in str(caught.value)
        assert "directly in the Document" in (caught.value.beanie_hint or "")


async def test_init_finds_a_value_stored_without_encryption():
    async with scratch_database() as database:
        await database["Person"].insert_one(
            {"name": "x", "password": "plain", "card": "c", "token": "t"}
        )
        with pytest.raises(InitError) as caught:
            await init_on(database, Person, keys=KEYS)
        assert "password" in str(caught.value)
        assert "plain" not in str(caught.value)
        assert "Keys(root=...)" in (caught.value.beanie_hint or "")


async def test_init_finds_values_that_these_keys_cannot_read():
    async with scratch_database() as database:
        await init_on(database, Person, keys=KEYS)
        await make_person().insert()
        other = Keys(root=b"OTHER-ROOT-0123456789abcdefghijklmnop")
        with pytest.raises(InitError) as caught:
            await init_on(database, Person, keys=other)
        assert "cannot be read with these keys" in str(caught.value)
        assert "p4ss" not in str(caught.value)
        assert "Keys(root=...)" in (caught.value.beanie_hint or "")


async def test_a_class_without_encrypted_fields_needs_no_keys():
    class PlainRecord(Document):
        name: str

    async with init(PlainRecord):
        await PlainRecord(name="n").insert()
        found = await PlainRecord.find_one()
        assert found is not None
        assert found.name == "n"


async def test_a_child_class_and_its_parent_read_each_others_rows():
    async with init(SecretParent, SecretChild, keys=KEYS):
        await SecretChild(secret="s1", extra="e").insert()
        found = await SecretParent.find_one(
            SecretParent.secret == "s1", with_children=True
        )
        assert isinstance(found, SecretChild)
        assert found.secret.reveal() == "s1"
        assert (
            await SecretChild.find(SecretChild.secret == "s1").count()
        ) == 1
        stored = await SecretParent.get_pymongo_collection().find_one()
        assert stored is not None
        header = header_of(bytes(stored["secret"]))
        assert header.key_name == "SecretParent.secret"


async def test_a_model_whose_keys_are_gone_says_so():
    async with init(Person, keys=KEYS):
        made = await make_person().insert()
        rows.forget(Person)
        with pytest.raises(StateError) as caught:
            await Person.get(made.id)
        assert "keys" in (caught.value.beanie_hint or "")


async def test_a_pipeline_update_of_an_encrypted_field_is_refused():
    async with init(Person, keys=KEYS):
        await make_person().insert()
        with pytest.raises(UpdateError) as caught:
            await Person.find_one(Person.name == "ann").update(
                [{"$set": {"password": "x"}}]
            )
        assert "password" in str(caught.value)
        assert "plain value" in str(caught.value)
        assert "save()" in (caught.value.beanie_hint or "")
        await Person.find_one(Person.name == "ann").update(
            [{"$set": {"name": "pipeline"}}]
        )
        assert await Person.find_one(Person.name == "pipeline") is not None


async def test_a_tracked_change_of_an_encrypted_field_fails_closed():
    async with init(TrackedRecord, keys=KEYS):
        made = await TrackedRecord(name="t", secret="old").insert()
        made.secret = "new"
        with pytest.raises(UpdateError) as caught:
            await made.save_changes()
        assert "secret" in str(caught.value)
        assert "plain value" in str(caught.value)
        assert "save()" in (caught.value.beanie_hint or "")
        await made.save()
        found = await TrackedRecord.get(made.id)
        assert found is not None
        assert found.secret.reveal() == "new"
        row = await TrackedRecord.get_pymongo_collection().find_one()
        assert row is not None
        assert not contains(row["secret"], "new")


async def test_a_bulk_writer_insert_encrypts():
    async with init(Person, keys=KEYS):
        async with BulkWriter() as writer:
            await Person.insert_one(make_person("bulk"), bulk_writer=writer)
        row = await raw_person(name="bulk")
        assert row is not None
        assert not contains(row["password"], "p4ss-bulk")
        found = await Person.find_one(Person.name == "bulk")
        assert found is not None
        assert found.password.reveal() == "p4ss-bulk"


async def test_the_filter_helper_leaves_other_filters_alone():
    async with init(Person, keys=KEYS):
        assert rows.encrypt_filter(Person, "not a filter") == "not a filter"
        same = {"name": "ann", "$expr": {"$gt": [1, 0]}}
        assert rows.encrypt_filter(Person, same) == same
        sealed = rows.encrypt_filter(Person, {"card": {"nested": 1}})
        assert isinstance(sealed["card"], Binary)
        assert rows.encrypt_filter(Person, {"card": None}) == {"card": None}


async def test_rename_into_or_out_of_an_encrypted_field_is_refused():
    async with init(Person, keys=KEYS):
        await make_person().insert()
        for rename in ({"name": "card"}, {"card": "name"}, {"card": "other"}):
            with pytest.raises(UpdateError) as caught:
                await Person.find_one(Person.name == "ann").update(
                    {"$rename": rename}
                )
            assert "card" in str(caught.value)
            assert "plain value" in str(caught.value)
            assert "save()" in (caught.value.beanie_hint or "")
        row = await raw_person()
        assert row is not None
        assert isinstance(row["card"], bytes | Binary)


@pytest.mark.parametrize(
    "stage",
    [
        {"$replaceWith": {"$mergeObjects": ["$$ROOT", {"card": "plain1"}]}},
        {"$replaceRoot": {"newRoot": {"card": "plain1"}}},
        {"$project": {"card": {"$literal": "plain1"}}},
    ],
    ids=["replaceWith", "replaceRoot", "project"],
)
async def test_a_pipeline_stage_that_can_write_a_field_is_refused(stage):
    async with init(Person, keys=KEYS):
        await make_person().insert()
        with pytest.raises(UpdateError) as caught:
            await Person.find_one(Person.name == "ann").update([stage])
        assert "encrypted" in str(caught.value)
        assert "plain value" in str(caught.value)
        assert "save()" in (caught.value.beanie_hint or "")
        row = await raw_person()
        assert row is not None
        assert isinstance(row["card"], bytes | Binary)


async def test_bytes_that_are_not_an_envelope_are_refused_in_an_update():
    async with init(Person, keys=KEYS):
        await make_person().insert()
        with pytest.raises(UpdateError) as caught:
            await Person.find_one(Person.name == "ann").update(
                Set({Person.card: Binary(b"plain-bytes-here")})
            )
        assert "card" in str(caught.value)
        assert "plain value" in str(caught.value)
        assert "save()" in (caught.value.beanie_hint or "")
