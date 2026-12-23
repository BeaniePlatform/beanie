"""A link to a class that is not set up (never given to `init_beanie`) can be
built from a bare id, compares and hashes by class and id, but every call that
needs the collection raises `CollectionNotInitializedError`; after the class is
initialized the same link object works. Both kinds of links say the same
thing."""

import copy
import json
import pickle

import pytest
from bson import DBRef, ObjectId
from pydantic import BaseModel, ValidationError
from pydantic_core import PydanticSerializationError

from beanie import Document
from beanie.exceptions import BeanieError, CollectionNotInitializedError
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.unit

MODES = ["python", "json"]

NOT_READY_TEXT = (
    "Archive has not been initialized. Give it to init_beanie before you "
    "build its documents or link to it."
)
NOT_READY_HINT = (
    "Pass Archive to init_beanie(document_models=[...]) before you build "
    "documents or links to it."
)


class Archive(Document):
    """Never given to init in the tests that say it is not ready."""

    n: int = 0


class ArchiveHolder(BaseModel):
    target: Link[Archive]


class ArchiveListHolder(BaseModel):
    items: list[Link[Archive]]


class ArchiveOptionalHolder(BaseModel):
    target: Link[Archive] | None = None


class ArchiveBackHolder(BaseModel):
    others: BackLink[Archive]


def build(model, mode, data):
    if mode == "python":
        return model.model_validate(data)
    return model.model_validate_json(json.dumps(data, default=str))


def pending(ident=None):
    ident = ObjectId() if ident is None else ident
    return ArchiveHolder.model_validate({"target": ident}).target, ident


def dump_error(call):
    """The error a dump of a link that is not ready raises. Pydantic wraps
    what a serializer raises, so the error is a PydanticSerializationError."""
    with pytest.raises(PydanticSerializationError) as caught:
        call()
    return caught.value


# --------------------------------------------------------- validation


@pytest.mark.parametrize("mode", MODES)
def test_a_good_bare_id_is_accepted(mode):
    ident = ObjectId()
    value = str(ident) if mode == "json" else ident
    holder = build(ArchiveHolder, mode, {"target": value})
    assert isinstance(holder.target, Link)
    assert holder.target.document_class is Archive


def test_a_good_bare_id_as_text_is_accepted_in_python_mode():
    holder = ArchiveHolder.model_validate({"target": str(ObjectId())})
    assert isinstance(holder.target, Link)


@pytest.mark.parametrize("mode", MODES)
def test_a_bad_bare_id_is_refused(mode):
    for bad in ["not an id", "123", ""]:
        with pytest.raises(ValidationError):
            build(ArchiveHolder, mode, {"target": bad})


@pytest.mark.parametrize("bad", [5, True, [ObjectId()], (ObjectId(),)])
def test_a_bare_value_of_the_wrong_kind_is_refused(bad):
    with pytest.raises(ValidationError):
        ArchiveHolder.model_validate({"target": bad})


def test_a_bare_id_in_optional_and_list_fields():
    first, second = ObjectId(), ObjectId()
    assert isinstance(
        ArchiveOptionalHolder.model_validate({"target": first}).target, Link
    )
    assert (
        ArchiveOptionalHolder.model_validate({"target": None}).target is None
    )
    holder = ArchiveListHolder.model_validate({"items": [first, str(second)]})
    assert all(isinstance(item, Link) for item in holder.items)
    assert len(holder.items) == 2


def test_the_check_never_reads_the_collection():
    # no error at the check, the error comes at the first read
    holder = ArchiveHolder.model_validate({"target": ObjectId()})
    assert holder.target is not None


# ----------------------------------------------- every call of the link


def test_ref_raises_with_the_text_and_the_hint():
    link, _ = pending()
    with pytest.raises(CollectionNotInitializedError) as caught:
        link.ref
    assert str(caught.value) == NOT_READY_TEXT
    assert caught.value.beanie_hint == NOT_READY_HINT


def test_to_ref_raises():
    link, _ = pending()
    with pytest.raises(CollectionNotInitializedError):
        link.to_ref()


@pytest.mark.parametrize("mode", MODES)
def test_dump_raises(mode):
    holder = ArchiveHolder.model_validate({"target": ObjectId()})
    error = dump_error(lambda: holder.model_dump(mode=mode))
    assert type(error) is PydanticSerializationError
    assert isinstance(error.__cause__, CollectionNotInitializedError)
    assert str(error.__cause__) == NOT_READY_TEXT


def test_dump_json_raises():
    holder = ArchiveHolder.model_validate({"target": ObjectId()})
    error = dump_error(lambda: holder.model_dump_json())
    assert type(error) is PydanticSerializationError
    # the JSON text path keeps only the message of the cause
    assert "CollectionNotInitializedError" in str(error)


def test_a_dump_of_a_list_with_a_not_ready_link_raises():
    holder = ArchiveListHolder.model_validate({"items": [ObjectId()]})
    error = dump_error(lambda: holder.model_dump())
    assert isinstance(error.__cause__, CollectionNotInitializedError)


async def test_fetch_raises():
    link, _ = pending()
    with pytest.raises(CollectionNotInitializedError):
        await link.fetch()


async def test_fetch_one_raises():
    link, _ = pending()
    with pytest.raises(CollectionNotInitializedError):
        await Link.fetch_one(link)


async def test_fetch_many_raises_also_for_one_of_several():
    link, _ = pending()
    ready = Link(DBRef("anywhere", ObjectId()), Archive)
    with pytest.raises(CollectionNotInitializedError):
        await Link.fetch_many([link])
    with pytest.raises(CollectionNotInitializedError):
        await Link.fetch_many([ready, link])


async def test_fetch_list_raises_also_for_one_of_several():
    link, _ = pending()
    with pytest.raises(CollectionNotInitializedError):
        await Link.fetch_list([link])
    with pytest.raises(CollectionNotInitializedError):
        await Link.fetch_list([Archive(n=1), link])


def test_a_link_made_from_a_dbref_or_a_reference_is_not_affected():
    ident = ObjectId()
    dbref = DBRef("anything", ident)
    holder = ArchiveHolder.model_validate({"target": dbref})
    assert holder.target.ref == dbref
    other = ArchiveHolder.model_validate(
        {"target": {"id": ident, "collection": "elsewhere"}}
    )
    assert other.target.ref == DBRef("elsewhere", ident)
    assert hash(other.target) == hash(Link(DBRef("elsewhere", ident), Archive))
    assert holder.model_dump(mode="json")["target"] == {
        "$ref": "anything",
        "$id": str(ident),
    }
    assert holder.model_dump()["target"] == dbref


# ------------------------------------------- copy, pickle and text


def test_copy_gives_an_equally_not_ready_link():
    link, ident = pending()
    for made in (copy.copy(link), copy.deepcopy(link)):
        assert isinstance(made, Link)
        assert made is not link
        assert made.document_class is Archive
        with pytest.raises(CollectionNotInitializedError):
            made.ref
        assert str(ident) in repr(made)


def test_pickle_gives_an_equally_not_ready_link():
    link, ident = pending()
    for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
        made = pickle.loads(pickle.dumps(link, protocol))
        assert isinstance(made, Link)
        assert made.document_class is Archive
        with pytest.raises(CollectionNotInitializedError):
            made.ref
        assert str(ident) in repr(made)


def test_a_holder_of_a_not_ready_link_copies_and_pickles():
    holder = ArchiveHolder.model_validate({"target": ObjectId()})
    for made in (
        holder.model_copy(deep=True),
        copy.deepcopy(holder),
        pickle.loads(pickle.dumps(holder)),
    ):
        assert isinstance(made.target, Link)
        with pytest.raises(CollectionNotInitializedError):
            made.target.ref


def test_the_text_shows_the_class_and_the_id_and_never_raises():
    link, ident = pending()
    text = repr(link)
    assert "Archive" in text
    assert str(ident) in text


# ----------------------------------------------------- a back link


def dump_cause(holder):
    """What a dump raises: pydantic wraps the error of a serializer, the
    cause is the error of Beanie."""
    with pytest.raises(PydanticSerializationError) as caught:
        holder.model_dump()
    return caught.value.__cause__


def test_a_back_link_to_a_class_that_is_not_ready_refuses_the_python_dump():
    holder = ArchiveBackHolder.model_validate({"others": None})
    assert isinstance(dump_cause(holder), CollectionNotInitializedError)


def test_the_error_of_a_back_link_is_a_beanie_error_and_names_the_class():
    holder = ArchiveBackHolder.model_validate({"others": None})
    cause = dump_cause(holder)
    assert isinstance(cause, BeanieError)
    assert "Archive" in str(cause)


def test_a_back_link_and_a_link_say_the_same_thing():
    link = ArchiveHolder.model_validate({"target": ObjectId()})
    back = ArchiveBackHolder.model_validate({"others": None})
    assert "has not been initialized" in str(dump_cause(link))
    assert "has not been initialized" in str(dump_cause(back))


def test_a_back_link_gives_one_text_in_the_python_and_the_json_dump():
    holder = ArchiveBackHolder.model_validate({"others": None})
    with pytest.raises(PydanticSerializationError) as caught:
        holder.model_dump(mode="json")
    json_cause = caught.value.__cause__
    assert isinstance(json_cause, CollectionNotInitializedError)
    python_cause = dump_cause(holder)
    assert str(json_cause) == str(python_cause) == NOT_READY_TEXT
    assert json_cause.beanie_hint == python_cause.beanie_hint == NOT_READY_HINT


def test_a_back_link_and_a_link_give_one_text_in_the_json_string_dump():
    link = ArchiveHolder.model_validate({"target": ObjectId()})
    back = ArchiveBackHolder.model_validate({"others": None})
    with pytest.raises(PydanticSerializationError) as from_link:
        link.model_dump_json()
    with pytest.raises(PydanticSerializationError) as from_back:
        back.model_dump_json()
    assert NOT_READY_TEXT in str(from_back.value)
    assert str(from_back.value) == str(from_link.value)


async def test_a_back_link_to_a_class_that_is_ready_dumps_as_before():
    holder = ArchiveBackHolder.model_validate({"others": None})
    async with init(Archive):
        assert holder.model_dump()["others"] is not None


# ------------------------------------------------ the same link after init


class Vault(Document):
    n: int = 0


class VaultHolder(BaseModel):
    target: Link[Vault]


async def test_the_same_link_works_after_the_class_is_initialized():
    ident = ObjectId()
    holder = VaultHolder.model_validate({"target": ident})
    link = holder.target
    with pytest.raises(CollectionNotInitializedError):
        link.ref
    async with init(Vault):
        name = Vault.beanie_model.collection_name
        assert link.ref == DBRef(name, ident)
        assert link.to_ref() == DBRef(name, ident)
        assert link == Link(DBRef(name, ident), Vault)
        assert hash(link) == hash(Link(DBRef(name, ident), Vault))
        assert holder.model_dump(mode="json") == {
            "target": {"$ref": name, "$id": str(ident)}
        }
        # no such document: the link itself
        assert await link.fetch() is link
        stored = await Vault(id=ident, n=3).insert()
        found = await link.fetch()
        assert found.id == stored.id
        assert found.n == 3
        assert await Link.fetch_one(link) == found
        assert await Link.fetch_many([link]) == [found]
