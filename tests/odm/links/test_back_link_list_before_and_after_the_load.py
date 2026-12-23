"""A list of back links before the load holds ONE placeholder `BackLink`;
loaded it holds the documents, `[]` when nobody points here (an optional list
nobody fills stays `None`). A write never writes the placeholder, and copy,
deepcopy and pickle keep one placeholder."""

import copy
import pickle

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Pupil(Document):
    name: str
    school: Link["School"] | None = None


class School(Document):
    title: str
    pupils: list[BackLink[Pupil]] = Field(
        json_schema_extra={"original_field": "school"}
    )
    alumni: list[BackLink[Pupil]] | None = Field(
        json_schema_extra={"original_field": "school"}
    )
    guests: list[BackLink[Pupil]] = Field(
        default_factory=list, json_schema_extra={"original_field": "school"}
    )
    nobody: list[BackLink[Pupil]] | None = Field(
        None, json_schema_extra={"original_field": "school"}
    )


@pytest.fixture
async def database():
    async with init(Pupil, School) as database:
        yield database


def _is_placeholder_list(value):
    return (
        isinstance(value, list)
        and len(value) == 1
        and isinstance(value[0], BackLink)
        and value[0].document_class is Pupil
        and not isinstance(value[0], Document)
    )


async def test_every_read_without_fetch_links_holds_the_placeholder(database):
    school = School(title="s", pupils=[], alumni=[])
    await school.insert()
    await Pupil(name="a", school=school).insert()

    by_get = await School.get(school.id)
    by_one = await School.find_one(School.id == school.id)
    by_many = (await School.find().to_list())[0]

    for loaded in (by_get, by_one, by_many):
        assert _is_placeholder_list(loaded.pupils)
        assert _is_placeholder_list(loaded.alumni)
        assert loaded.guests == []


async def test_a_loaded_list_without_documents_is_empty(database):
    school = School(title="s", pupils=[], alumni=[])
    await school.insert()

    loaded = await School.get(school.id, fetch_links=True)

    assert loaded.pupils == []
    # an optional list that nobody fills stays None (decision odm-20)
    assert loaded.alumni is None


async def test_a_loaded_list_holds_the_documents(database):
    school = School(title="s", pupils=[], alumni=[])
    await school.insert()
    pupil = await Pupil(name="a", school=school).insert()

    loaded = await School.get(school.id, fetch_links=True)

    assert [p.id for p in loaded.pupils] == [pupil.id]


def test_a_built_document_holds_the_placeholder(database):
    built = School(title="s")

    assert _is_placeholder_list(built.pupils)
    assert _is_placeholder_list(built.alumni)
    assert built.guests == []


async def test_save_writes_no_back_link_and_keeps_the_placeholder(database):
    school = await School(title="s").insert()
    loaded = await School.get(school.id)

    loaded.title = "t"
    await loaded.save()

    assert _is_placeholder_list(loaded.pupils)
    row = await School.get_pymongo_collection().find_one({"_id": school.id})
    assert "pupils" not in row
    assert "alumni" not in row
    assert row["title"] == "t"


async def test_copy_deepcopy_and_pickle_keep_one_placeholder(database):
    school = await School(title="s").insert()
    loaded = await School.get(school.id)

    assert _is_placeholder_list(copy.copy(loaded).pupils)
    assert _is_placeholder_list(copy.deepcopy(loaded).pupils)
    assert _is_placeholder_list(pickle.loads(pickle.dumps(loaded)).pupils)


async def test_json_dump_of_the_placeholder_names_only_the_collection(
    database,
):
    school = await School(title="s").insert()
    loaded = await School.get(school.id)

    dumped = loaded.model_dump(mode="json")

    assert dumped["pupils"] == [
        {"collection": Pupil.get_pymongo_collection().name}
    ]
    back = School.model_validate_json(loaded.model_dump_json())
    assert _is_placeholder_list(back.pupils)


def test_an_absent_list_back_link_is_the_placeholder_unless_it_has_a_default(
    database,
):
    """Upgrade check item 202: the changelog said `[]` / `None` for a list that is not
    given; only a default of its own gives them (2.2.0 gave the placeholder to
    every one of these fields)."""
    school = School.model_validate({"title": "s"})
    assert _is_placeholder_list(school.pupils)
    assert _is_placeholder_list(school.alumni)
    assert school.guests == []
    assert school.nobody is None
