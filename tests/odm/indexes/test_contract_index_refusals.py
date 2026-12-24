"""What `init_beanie` refuses about indexes, and what the refusal says
(docs/odm/indexes.md "Index on one field", "Index on several fields" and
"What happens at start"): two indexes of one list with one name, an
`Indexed()` mark that cannot work (inside an embedded model, a dataclass or a
`TypedDict`, a second mark on one field), and the conflicts that the database
reports while the indexes are made (an index of the same name with other
options, an index on the same key under another name, data that breaks a unique
index)."""

import dataclasses
from typing import Annotated, NotRequired, Required

import pytest
from pydantic import BaseModel
from pydantic.dataclasses import dataclass
from pymongo import IndexModel
from pymongo.errors import DuplicateKeyError, OperationFailure
from typing_extensions import TypedDict

from beanie import Document
from beanie.exceptions import ExternalError, ModelError
from beanie.fields import Indexed
from tests.support.database import init, init_on, scratch_database
from tests.support.indexes import index_names, index_state

pytestmark = pytest.mark.contract

REPLACE_HINT = (
    "Run init_beanie(..., allow_index_dropping=True) once to replace the "
    "index, or remove the index in the database."
)
DUPLICATE_HINT = (
    "Change or remove the documents that repeat the value, or make the "
    "index not unique."
)


class Venue(Document):
    city: str = ""
    street: str = ""

    class Settings:
        indexes = [
            IndexModel([("city", 1)], name="same"),
            IndexModel([("street", 1)], name="same"),
        ]


class Address(BaseModel):
    city: Annotated[str, Indexed()] = ""


class Customer(Document):
    address: Address = Address()


class Parcel(Document):
    senders: list[Address] = []


class Directory(Document):
    places: dict[str, Address] = {}


class Residence(Document):
    home: Address | None = None


class Wrapper(BaseModel):
    inner: Address = Address()


class Holder(Document):
    wrapper: Wrapper = Wrapper()


@dataclass
class Site:
    city: Annotated[str, Indexed()] = ""


@dataclasses.dataclass
class Plain:
    city: Annotated[str, Indexed()] = ""


class Lot(Document):
    plain: Plain = Plain()


class Leaflet(TypedDict, total=False):
    code: Required[Annotated[str, Indexed()]]
    note: str


class Mailing(Document):
    leaflet: Leaflet


class Flyer(TypedDict):
    code: NotRequired[Annotated[str, Indexed()]]


class Bulletin(Document):
    flyer: Flyer


class Seal(TypedDict):
    code: Annotated[str, Indexed()]


class Wax(Seal):
    colour: str


class Letter(Document):
    wax: Wax


class Stamp(TypedDict):
    code: Annotated[str, Indexed()]


class Depot(Document):
    site: Site = Site()


class Archive(Document):
    stamp: Stamp


class Chain(Document):
    sites: list[Site] = []


class Registry(Document):
    stamps: dict[str, Stamp] = {}


class Branch(Document):
    site: Site | None = None


class Campus(BaseModel):
    site: Site = Site()


class University(Document):
    campus: Campus = Campus()


class TwoMarks(Document):
    code: Annotated[str, Indexed(unique=True), Indexed(name="second_mark")] = (
        ""
    )


class TwoMarksOptional(Document):
    code: Annotated[str, Indexed(), Indexed(unique=True)] | None = None


class Article(Document):
    slug: Annotated[str, Indexed(unique=True)]


async def test_two_entries_of_one_list_with_one_name_are_refused_with_a_hint():
    with pytest.raises(ModelError) as caught:
        async with init(Venue):
            pass

    assert str(caught.value) == "two indexes of Venue are named 'same'"
    assert caught.value.beanie_hint == "Give each index its own name."


async def test_the_name_check_makes_no_collection():
    async with scratch_database("names") as database:
        with pytest.raises(ModelError):
            await init_on(database, Venue)

        assert await database.list_collection_names() == []


async def test_an_index_mark_inside_an_embedded_model_is_refused_with_a_hint():
    with pytest.raises(ModelError) as caught:
        async with init(Customer):
            pass

    assert str(caught.value) == (
        "Customer.address: Indexed() on Address.city has no effect inside "
        "an embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('address.city', 1)])."
    )


async def test_an_index_mark_inside_a_list_of_embedded_models_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(Parcel):
            pass

    assert str(caught.value) == (
        "Parcel.senders: Indexed() on Address.city has no effect inside "
        "an embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('senders.city', 1)])."
    )


async def test_a_mark_inside_the_values_of_a_dict_names_the_path_with_a_key():
    with pytest.raises(ModelError) as caught:
        async with init(Directory):
            pass

    assert str(caught.value) == (
        "Directory.places: Indexed() on Address.city has no effect inside "
        "an embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('places.<key>.city', 1)]), replacing <key> with the "
        "key you index."
    )


async def test_a_mark_inside_an_optional_embedded_model_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(Residence):
            pass

    assert str(caught.value) == (
        "Residence.home: Indexed() on Address.city has no effect inside "
        "an embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('home.city', 1)])."
    )


async def test_a_mark_inside_an_embedded_model_of_an_embedded_model_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(Holder):
            pass

    assert str(caught.value) == (
        "Holder.wrapper.inner: Indexed() on Address.city has no effect "
        "inside an embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('wrapper.inner.city', 1)])."
    )


async def test_an_index_mark_inside_a_dataclass_is_refused_with_a_hint():
    with pytest.raises(ModelError) as caught:
        async with init(Depot):
            pass

    assert str(caught.value) == (
        "Depot.site: Indexed() on Site.city has no effect inside an embedded "
        "model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('site.city', 1)])."
    )


async def test_an_index_mark_inside_a_typed_dict_is_refused_with_a_hint():
    with pytest.raises(ModelError) as caught:
        async with init(Archive):
            pass

    assert str(caught.value) == (
        "Archive.stamp: Indexed() on Stamp.code has no effect inside an "
        "embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('stamp.code', 1)])."
    )


async def test_a_mark_inside_a_stdlib_dataclass_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(Lot):
            pass

    assert str(caught.value) == (
        "Lot.plain: Indexed() on Plain.city has no effect inside an "
        "embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('plain.city', 1)])."
    )


async def test_a_mark_inside_a_required_key_of_a_typed_dict_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(Mailing):
            pass

    assert str(caught.value) == (
        "Mailing.leaflet: Indexed() on Leaflet.code has no effect inside an "
        "embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('leaflet.code', 1)])."
    )


async def test_a_mark_inside_a_not_required_key_of_a_typed_dict_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(Bulletin):
            pass

    assert str(caught.value) == (
        "Bulletin.flyer: Indexed() on Flyer.code has no effect inside an "
        "embedded model"
    )


async def test_a_mark_in_the_parent_of_a_typed_dict_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(Letter):
            pass

    assert str(caught.value) == (
        "Letter.wax: Indexed() on Wax.code has no effect inside an "
        "embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('wax.code', 1)])."
    )


async def test_a_mark_inside_a_list_of_dataclasses_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(Chain):
            pass

    assert str(caught.value) == (
        "Chain.sites: Indexed() on Site.city has no effect inside an "
        "embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('sites.city', 1)])."
    )


async def test_a_mark_inside_the_typed_dicts_of_a_dict_names_the_path_with_a_key():
    with pytest.raises(ModelError) as caught:
        async with init(Registry):
            pass

    assert str(caught.value) == (
        "Registry.stamps: Indexed() on Stamp.code has no effect inside an "
        "embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('stamps.<key>.code', 1)]), replacing <key> with the "
        "key you index."
    )


async def test_a_mark_inside_an_optional_dataclass_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(Branch):
            pass

    assert str(caught.value) == (
        "Branch.site: Indexed() on Site.city has no effect inside an "
        "embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('site.city', 1)])."
    )


async def test_a_mark_inside_a_dataclass_of_an_embedded_model_is_refused():
    with pytest.raises(ModelError) as caught:
        async with init(University):
            pass

    assert str(caught.value) == (
        "University.campus.site: Indexed() on Site.city has no effect "
        "inside an embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('campus.site.city', 1)])."
    )


async def test_a_field_with_two_index_marks_is_refused_with_a_hint():
    with pytest.raises(ModelError) as caught:
        async with init(TwoMarks):
            pass

    assert str(caught.value) == "TwoMarks.code has two Indexed marks"
    assert caught.value.beanie_hint == (
        "Use one Indexed(...) per field and put further indexes in "
        "Settings.indexes."
    )


async def test_two_index_marks_inside_an_optional_field_are_refused_too():
    with pytest.raises(ModelError) as caught:
        async with init(TwoMarksOptional):
            pass

    assert str(caught.value) == "TwoMarksOptional.code has two Indexed marks"


async def test_nested_indexed_type_inside_annotated_is_refused_with_a_hint():
    with pytest.warns(DeprecationWarning, match="Indexed\\(type"):

        class NestedIndexed(Document):
            slug: Annotated[str, Indexed(str, unique=True)]

    with pytest.raises(ModelError) as caught:
        async with init(NestedIndexed):
            pass

    assert "NestedIndexed.slug" in str(caught.value)
    assert "Annotated" in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Write Annotated[str, Indexed(unique=True)]."
    )


async def test_nested_indexed_type_inside_optional_annotated_is_refused():
    with pytest.warns(DeprecationWarning, match="Indexed\\(type"):

        class NestedIndexedOptional(Document):
            slug: Annotated[str, Indexed(str, unique=True)] | None = None

    with pytest.raises(ModelError) as caught:
        async with init(NestedIndexedOptional):
            pass

    assert "NestedIndexedOptional.slug" in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Write Annotated[str, Indexed(unique=True)]."
    )


async def test_nested_indexed_type_inside_list_annotated_is_refused():
    with pytest.warns(DeprecationWarning, match="Indexed\\(type"):

        class NestedIndexedList(Document):
            tags: list[Annotated[str, Indexed(str)]] = []

    with pytest.raises(ModelError) as caught:
        async with init(NestedIndexedList):
            pass

    assert "NestedIndexedList.tags" in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Write Annotated[str, Indexed(unique=True)]."
    )


async def test_an_index_of_the_same_name_with_other_options_says_what_to_do():
    async with scratch_database("conflict") as database:
        await database["Article"].create_index("slug", name="slug_1")

        with pytest.raises(OperationFailure) as caught:
            await init_on(database, Article)

        state = await index_state(database["Article"])

    error = caught.value
    assert isinstance(error, ExternalError)
    assert str(error) == (
        "the indexes ['slug_1'] of the collection 'Article' cannot be "
        "created: the database holds an index with the same name and other "
        "options (code 86)"
    )
    assert error.beanie_hint == REPLACE_HINT
    assert error.beanie_code == "index_conflict"
    assert error.code == 86
    assert type(error.__cause__) is OperationFailure
    assert error.details["errmsg"].startswith(
        "An existing index has the same name as the requested index"
    )
    assert state["slug_1"] == {"key": [("slug", 1)]}


async def test_an_index_on_the_same_key_under_another_name_says_what_to_do():
    async with scratch_database("othername") as database:
        await database["Article"].create_index(
            "slug", name="by_hand", unique=True
        )

        with pytest.raises(OperationFailure) as caught:
            await init_on(database, Article)

        names = await index_names(database["Article"])

    error = caught.value
    assert isinstance(error, ExternalError)
    assert str(error) == (
        "the indexes ['slug_1'] of the collection 'Article' cannot be "
        "created: the database holds an index on the same keys under "
        "another name (code 85)"
    )
    assert error.beanie_hint == REPLACE_HINT
    assert error.beanie_code == "index_conflict"
    assert error.code == 85
    assert names == ["by_hand"]


async def test_data_that_breaks_a_unique_index_says_what_to_do():
    async with scratch_database("dup") as database:
        await database["Article"].insert_many(
            [{"slug": "a"}, {"slug": "d"}, {"slug": "d"}]
        )

        with pytest.raises(DuplicateKeyError) as caught:
            await init_on(database, Article)

        names = await index_names(database["Article"])

    error = caught.value
    assert isinstance(error, ExternalError)
    assert str(error) == (
        "the indexes ['slug_1'] of the collection 'Article' cannot be "
        "created: the data holds the same value twice (code 11000)"
    )
    assert error.beanie_hint == DUPLICATE_HINT
    assert error.beanie_code == "index_duplicate_key"
    assert error.code == 11000
    assert type(error.__cause__) is DuplicateKeyError
    assert names == []
