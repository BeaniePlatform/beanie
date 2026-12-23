"""What one `init_beanie` call knows about the classes of a collection (family
index preservation, independent class refusal, collection-scoped dropping,
time-series option agreement) and `add_database` model-list enforcement."""

import pytest
from pymongo import IndexModel

from beanie import Document, init_beanie
from beanie.database import Database, add_database
from beanie.exceptions import DatabaseMismatchError, InitError
from beanie.settings import Granularity, TimeSeriesConfig
from tests.support.commands import CommandLog
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


# Class family sharing one collection


class TreeParent(Document):
    kind: str = ""

    class Settings:
        name = "call_list_tree"
        is_root = True


class TreeChildLeft(TreeParent):
    left_code: str = ""

    class Settings:
        indexes = [IndexModel([("left_code", 1)], name="child_left_idx")]


class TreeChildRight(TreeParent):
    right_code: str = ""

    class Settings:
        indexes = [IndexModel([("right_code", 1)], name="child_right_idx")]


# Independent classes sharing one collection name


class ConflictFirst(Document):
    value: int = 0

    class Settings:
        name = "call_list_conflict"
        indexes = [IndexModel([("value", 1)], name="conflict_value_idx")]


class ConflictSecond(Document):
    label: str = ""

    class Settings:
        name = "call_list_conflict"


class LaterFirst(Document):
    value: int = 0

    class Settings:
        name = "call_list_later"


class LaterSecond(Document):
    label: str = ""

    class Settings:
        name = "call_list_later"


class SoloItem(Document):
    score: int = 0

    class Settings:
        name = "call_list_solo"
        indexes = [IndexModel([("score", 1)], name="score_idx")]


class SeriesRoot(Document):
    recorded_at: int = 0

    class Settings:
        name = "call_list_series"
        is_root = True


class SeriesFine(SeriesRoot):
    class Settings:
        timeseries = TimeSeriesConfig(
            time_field="recorded_at", granularity=Granularity.SECONDS
        )


class SeriesCoarse(SeriesRoot):
    class Settings:
        timeseries = TimeSeriesConfig(
            time_field="recorded_at", granularity=Granularity.HOURS
        )


class Card(Document):
    title: str = ""

    class Settings:
        name = "extra_db_cards"


class Slip(Document):
    title: str = ""

    class Settings:
        name = "extra_db_slips"


@pytest.fixture
async def database():
    async with scratch_database("call_list") as database:
        yield database


async def index_names(database, name):
    return sorted(await database[name].index_information())


# Family index preservation across calls and orders


@pytest.mark.parametrize("order", ["parent_first", "parent_last"])
async def test_index_of_a_later_family_member_is_never_dropped(order):
    log = CommandLog()
    async with scratch_database("call_list_drop", listeners=[log]) as database:
        await init_beanie(database=database, document_models=[TreeChildLeft])
        models = [TreeParent, TreeChildLeft]
        if order == "parent_last":
            models.reverse()
        log.clear()
        await init_beanie(
            database=database,
            document_models=models,
            allow_index_dropping=True,
        )
        names = await index_names(database, "call_list_tree")

    assert "dropIndexes" not in log.names
    assert names == ["_id_", "child_left_idx"]


async def test_two_children_with_indexes_keep_both(database):
    await init_beanie(
        database=database,
        document_models=[TreeChildLeft, TreeChildRight],
        allow_index_dropping=True,
    )
    assert await index_names(database, "call_list_tree") == [
        "_id_",
        "child_left_idx",
        "child_right_idx",
    ]


async def test_family_members_set_up_in_an_earlier_call_count_too(database):
    await init_beanie(database=database, document_models=[TreeChildLeft])
    await init_beanie(
        database=database,
        document_models=[TreeParent],
        allow_index_dropping=True,
    )
    assert await index_names(database, "call_list_tree") == [
        "_id_",
        "child_left_idx",
    ]


# Independent classes on one collection


async def test_independent_classes_on_one_collection_are_refused(database):
    with pytest.raises(InitError) as caught:
        await init_beanie(
            database=database,
            document_models=[ConflictFirst, ConflictSecond],
            allow_index_dropping=True,
        )

    text = str(caught.value)
    assert "ConflictFirst" in text
    assert "ConflictSecond" in text
    assert "call_list_conflict" in text
    assert caught.value.beanie_hint
    assert "call_list_conflict" not in await database.list_collection_names()


async def test_a_later_call_with_an_independent_class_is_refused(database):
    await init_beanie(database=database, document_models=[LaterFirst])
    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=[LaterSecond])

    text = str(caught.value)
    assert "LaterFirst" in text
    assert "LaterSecond" in text
    assert "call_list_later" in text
    assert caught.value.beanie_hint
    await LaterFirst(value=1).insert()
    assert await LaterFirst.find_all().count() == 1


async def test_the_same_class_again_is_allowed(database):
    await init_beanie(database=database, document_models=[SoloItem])
    await init_beanie(database=database, document_models=[SoloItem])
    assert await index_names(database, "call_list_solo") == [
        "_id_",
        "score_idx",
    ]


async def test_other_collections_are_decided_by_their_own_classes(database):
    await init_beanie(database=database, document_models=[SoloItem])
    await database["call_list_solo"].create_index(
        [("stray", 1)], name="stray_idx"
    )
    await init_beanie(
        database=database,
        document_models=[SoloItem, TreeParent],
        allow_index_dropping=True,
    )
    assert await index_names(database, "call_list_solo") == [
        "_id_",
        "score_idx",
    ]


# Time-series options across classes in one call


@pytest.mark.parametrize("order", ["fine_first", "coarse_first"])
async def test_different_time_series_options_are_refused_before_any_create(
    database, order
):
    models = [SeriesRoot, SeriesFine, SeriesCoarse]
    if order == "coarse_first":
        models = [SeriesRoot, SeriesCoarse, SeriesFine]
    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=models)

    text = str(caught.value)
    assert "SeriesFine" in text
    assert "SeriesCoarse" in text
    assert "granularity" in text
    assert "seconds" in text
    assert "hours" in text
    assert caught.value.beanie_hint
    assert "call_list_series" not in await database.list_collection_names()


async def test_same_time_series_options_are_fine(database):
    await init_beanie(
        database=database, document_models=[SeriesRoot, SeriesFine]
    )
    assert "call_list_series" in await database.list_collection_names()


# add_database model-list enforcement and scoping


async def test_add_database_requires_document_models_keyword(database):
    async with scratch_database("extra_req") as extra:
        await init_beanie(database=database, document_models=[Card])
        with pytest.raises(TypeError, match="document_models"):
            await add_database(extra, **{})


async def test_add_database_empty_models_sets_error_code_and_hint(database):
    async with scratch_database("extra_empty") as extra:
        await init_beanie(database=database, document_models=[Card])
        with pytest.raises(InitError) as caught:
            await add_database(extra, document_models=[])

    assert caught.value.beanie_code == "no_models"
    assert "document_models" in (caught.value.beanie_hint or "")


async def test_add_database_named_models_work_in_the_new_database(database):
    async with scratch_database("extra_named") as extra:
        await init_beanie(database=database, document_models=[Card, Slip])
        await add_database(extra, document_models=[Card])
        async with Database(extra):
            await Card(title="in extra").insert()
        assert await extra["extra_db_cards"].count_documents({}) == 1


async def test_add_database_unnamed_model_raises_database_mismatch(database):
    async with scratch_database("extra_unnamed") as extra:
        await init_beanie(database=database, document_models=[Card, Slip])
        await add_database(extra, document_models=[Card])
        async with Database(extra):
            with pytest.raises(
                DatabaseMismatchError, match="add_database"
            ) as caught:
                Slip.find()

        assert caught.value.beanie_hint


def test_add_database_docstring_example_names_document_models():
    doc = add_database.__doc__ or ""
    calls = [
        line for line in doc.splitlines() if "await add_database(" in line
    ]
    assert calls, doc
    assert all("document_models=" in line for line in calls), calls
