"""The collection step of `init_beanie` and `add_database`: collection naming,
family root sharing, time-series creation and validation (including on
`add_database`), `InitOptions` defaults and flags, and routing search index
reconciliation to the target database."""

import dataclasses
from datetime import datetime

import pytest
from pymongo.errors import OperationFailure

from beanie import Document, init_beanie
from beanie._odm.binding import family_of
from beanie._odm.settings.timeseries import Granularity, TimeSeriesConfig
from beanie._odm.utils.init.document import DocumentInitializer
from beanie._odm.utils.init.options import InitOptions
from beanie._odm.utils.init.server_info import ServerInfo
from beanie.database import add_database
from beanie.exceptions import (
    InitError,
    NotSupportedError,
    SearchNotSupportedError,
)
from beanie.fields import SearchIndex
from tests.support.commands import CommandLog
from tests.support.database import (
    require_plain_server,
    require_server_version,
    scratch_database,
)

pytestmark = pytest.mark.feature


class SensorReading(Document):
    recorded_at: datetime

    class Settings:
        timeseries = TimeSeriesConfig(time_field="recorded_at")


class SearchableArticle(Document):
    title: str

    class Settings:
        search_indexes = [SearchIndex(name="title_idx", dynamic=True)]


@pytest.fixture
async def database():
    async with scratch_database("collection_step") as database:
        yield database


async def collection_options(database, name):
    found = await database.list_collections(filter={"name": name})
    items = [item async for item in found]
    assert items, f"no collection {name}"
    return items[0]["options"]


# Collection naming and family sharing


async def test_the_default_collection_name_is_the_class_name(database):
    class Gadget(Document):
        pass

    await init_beanie(database=database, document_models=[Gadget])

    assert Gadget.beanie_model.collection_name == "Gadget"
    assert Gadget.get_pymongo_collection().name == "Gadget"


async def test_an_empty_name_means_the_class_name(database):
    class Gizmo(Document):
        class Settings:
            name = ""

    await init_beanie(database=database, document_models=[Gizmo])

    assert Gizmo.beanie_model.collection_name == "Gizmo"


async def test_a_settings_name_is_used_as_written(database):
    class Widget(Document):
        class Settings:
            name = "with space"

    await init_beanie(database=database, document_models=[Widget])
    await Widget().insert()

    assert Widget.beanie_model.collection_name == "with space"
    assert await database["with space"].count_documents({}) == 1


async def test_a_class_without_timeseries_makes_no_collection(database):
    class SilentRecord(Document):
        pass

    await init_beanie(database=database, document_models=[SilentRecord])

    assert "SilentRecord" not in await database.list_collection_names()


async def test_members_share_the_collection_of_the_root(database):
    class Shape(Document):
        class Settings:
            is_root = True
            name = "shapes_all"

    class Circle(Shape):
        radius: int = 1

    class Square(Shape):
        side: int = 1

        class Settings:
            class_value = "square_alias"

    await init_beanie(
        database=database, document_models=[Shape, Circle, Square]
    )
    await Circle().insert()
    await Square().insert()

    assert Circle.beanie_model.collection_name == "shapes_all"
    assert Square.beanie_model.collection_name == "shapes_all"
    rows = [row async for row in database["shapes_all"].find({})]
    assert sorted(row["_class_id"] for row in rows) == [
        "Shape.Circle",
        "square_alias",
    ]
    found = await Shape.find_many({}, with_children=True).to_list()
    assert sorted(type(item).__name__ for item in found) == [
        "Circle",
        "Square",
    ]


async def test_members_work_when_listed_before_their_root(database):
    class Shape(Document):
        class Settings:
            is_root = True

    class Circle(Shape):
        pass

    await init_beanie(database=database, document_models=[Circle, Shape])

    assert Circle.beanie_model.collection_name == "Shape"


async def test_the_same_class_again_gets_the_same_registration(database):
    class Shape(Document):
        class Settings:
            is_root = True

    class Circle(Shape):
        pass

    await init_beanie(database=database, document_models=[Shape, Circle])
    await init_beanie(database=database, document_models=[Shape, Circle])

    assert Circle.beanie_model.collection_name == "Shape"
    assert list(family_of(Shape).children) == ["Shape.Circle"]


# Time series on init_beanie


async def test_a_missing_time_series_collection_is_created(database):
    class Reading(Document):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(
                time_field="recorded_at",
                meta_field="sensor",
                granularity=Granularity.MINUTES,
                expire_after_seconds=3600,
            )

    await init_beanie(database=database, document_models=[Reading])

    options = await collection_options(database, "Reading")
    assert options["timeseries"]["timeField"] == "recorded_at"
    assert options["timeseries"]["metaField"] == "sensor"
    assert options["timeseries"]["granularity"] == "minutes"
    assert options["expireAfterSeconds"] == 3600


async def test_an_existing_equal_time_series_collection_is_used(database):
    await database.create_collection(
        "Reading",
        timeseries={"timeField": "recorded_at", "granularity": "hours"},
    )

    class Reading(Document):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(
                time_field="recorded_at", granularity=Granularity.HOURS
            )

    await init_beanie(database=database, document_models=[Reading])
    await Reading(recorded_at=datetime(2025, 1, 1)).insert()

    assert await database["Reading"].count_documents({}) == 1


async def test_options_the_model_leaves_unset_are_not_compared(database):
    await database.create_collection(
        "Reading",
        timeseries={
            "timeField": "recorded_at",
            "metaField": "sensor",
            "granularity": "minutes",
        },
    )

    class Reading(Document):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(time_field="recorded_at")

    await init_beanie(database=database, document_models=[Reading])
    assert Reading.beanie_model.collection_name == "Reading"


async def test_a_different_option_is_refused_with_both_values(database):
    await database.create_collection(
        "Reading",
        timeseries={"timeField": "recorded_at", "granularity": "minutes"},
    )

    class Reading(Document):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(
                time_field="recorded_at", granularity=Granularity.HOURS
            )

    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=[Reading])

    text = str(caught.value)
    assert "Reading" in text
    assert "granularity" in text
    assert "hours" in text
    assert "minutes" in text
    assert caught.value.beanie_hint


async def test_a_plain_collection_of_that_name_is_refused(database):
    await database.create_collection("Reading")

    class Reading(Document):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(time_field="recorded_at")

    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=[Reading])

    assert "time series" in str(caught.value)
    assert caught.value.beanie_hint
    options = await collection_options(database, "Reading")
    assert "timeseries" not in options


async def test_a_different_time_field_is_refused(database):
    await database.create_collection(
        "Reading", timeseries={"timeField": "captured_at"}
    )

    class Reading(Document):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(time_field="recorded_at")

    with pytest.raises(InitError, match="time_field") as caught:
        await init_beanie(database=database, document_models=[Reading])

    assert caught.value.beanie_hint


async def test_the_old_rounding_name_counts_as_the_new_one(database):
    await require_server_version(database.client, (6, 3))
    await database.create_collection(
        "Reading",
        timeseries={
            "timeField": "recorded_at",
            "bucketMaxSpanSeconds": 3600,
            "bucketRoundingSeconds": 3600,
        },
    )
    with pytest.warns(DeprecationWarning, match="bucket_rounding_second"):

        class Reading(Document):
            recorded_at: datetime

            class Settings:
                timeseries = TimeSeriesConfig(
                    time_field="recorded_at",
                    bucket_max_span_seconds=3600,
                    bucket_rounding_second=3600,
                )

    with pytest.warns(DeprecationWarning, match="bucket_rounding_second"):
        result = await init_beanie(
            database=database, document_models=[Reading]
        )
    await result.close()

    class MismatchedReading(Document):
        recorded_at: datetime

        class Settings:
            name = "Reading"
            timeseries = TimeSeriesConfig(
                time_field="recorded_at",
                bucket_max_span_seconds=3600,
                bucket_rounding_seconds=60,
            )

    with pytest.raises(InitError, match="bucket_rounding_seconds") as caught:
        await init_beanie(
            database=database, document_models=[MismatchedReading]
        )

    assert caught.value.beanie_hint


async def test_fast_start_refuses_a_time_series_class(database):
    class Reading(Document):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(time_field="recorded_at")

    with pytest.raises(NotSupportedError, match="timeseries") as caught:
        await init_beanie(
            database=database, document_models=[Reading], fast_start=True
        )

    assert caught.value.beanie_hint


async def test_options_the_server_refuses_pass_through(database):
    class Reading(Document):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(
                time_field="recorded_at",
                granularity=Granularity.HOURS,
                bucket_max_span_seconds=60,
                bucket_rounding_seconds=60,
            )

    with pytest.raises(OperationFailure):
        await init_beanie(database=database, document_models=[Reading])


async def test_the_same_time_series_class_again_makes_nothing_new(database):
    class Reading(Document):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(
                time_field="recorded_at", granularity=Granularity.SECONDS
            )

    await init_beanie(database=database, document_models=[Reading])
    await init_beanie(database=database, document_models=[Reading])

    options = await collection_options(database, "Reading")
    assert options["timeseries"]["granularity"] == "seconds"


async def test_a_root_of_time_series_members_makes_a_time_series(database):
    class Stream(Document):
        class Settings:
            is_root = True

    class LeftStream(Stream):
        recorded_at: datetime

        class Settings:
            timeseries = TimeSeriesConfig(time_field="recorded_at")

    await init_beanie(database=database, document_models=[Stream, LeftStream])

    options = await collection_options(database, "Stream")
    assert options["timeseries"]["timeField"] == "recorded_at"


def _series_family(child_config=None):
    class Vehicle(Document):
        recorded_at: datetime

        class Settings:
            is_root = True
            timeseries = TimeSeriesConfig(time_field="recorded_at")

    if child_config is None:

        class Car(Vehicle):
            pass

    else:

        class Car(Vehicle):
            class Settings:
                timeseries = child_config

    return Vehicle, Car


@pytest.mark.parametrize("reverse", [False, True])
async def test_a_family_makes_its_time_series_collection_once(
    database, reverse
):
    vehicle, car = _series_family(TimeSeriesConfig(time_field="recorded_at"))
    models = [car, vehicle] if reverse else [vehicle, car]

    await init_beanie(database=database, document_models=models)

    options = await collection_options(database, "Vehicle")
    assert options["timeseries"]["timeField"] == "recorded_at"


async def test_family_members_with_different_options_are_refused(database):
    vehicle, car = _series_family(TimeSeriesConfig(time_field="captured_at"))

    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=[vehicle, car])

    text = str(caught.value)
    assert "Vehicle" in text
    assert "Car" in text
    assert "time_field" in text
    assert caught.value.beanie_hint
    assert "Vehicle" not in await database.list_collection_names()


async def test_a_member_without_the_setting_compares_nothing(database):
    vehicle, car = _series_family()

    await init_beanie(database=database, document_models=[vehicle, car])

    options = await collection_options(database, "Vehicle")
    assert options["timeseries"]["timeField"] == "recorded_at"


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "root_config,child_config,option",
    [
        (
            TimeSeriesConfig(
                time_field="recorded_at", expire_after_seconds=3600
            ),
            TimeSeriesConfig(time_field="recorded_at", meta_field="sensor"),
            "expire_after_seconds",
        ),
        (
            TimeSeriesConfig(time_field="recorded_at", meta_field="sensor"),
            TimeSeriesConfig(time_field="recorded_at"),
            "meta_field",
        ),
        (
            TimeSeriesConfig(
                time_field="recorded_at", expire_after_seconds=3600
            ),
            TimeSeriesConfig(time_field="recorded_at"),
            "expire_after_seconds",
        ),
    ],
)
async def test_an_option_set_by_one_member_only_is_a_difference(
    database, root_config, child_config, option, reverse
):
    class TelemetryRoot(Document):
        recorded_at: datetime
        sensor: str = ""

        class Settings:
            is_root = True
            timeseries = root_config

    class TelemetryChild(TelemetryRoot):
        class Settings:
            timeseries = child_config

    models = (
        [TelemetryChild, TelemetryRoot]
        if reverse
        else [TelemetryRoot, TelemetryChild]
    )
    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=models)

    assert option in str(caught.value)
    assert caught.value.beanie_hint
    assert await database.list_collection_names() == []


# Time series on add_database


async def test_add_database_creates_time_series_and_handles_concurrent_create(
    database,
):
    async with scratch_database("ts_extra") as extra:
        await init_beanie(database=database, document_models=[SensorReading])
        await add_database(extra, document_models=[SensorReading])
        await add_database(extra, document_models=[SensorReading])

        # Exercise the race where ServerInfo has not seen the collection yet
        # while the collection already exists on the server.
        stale_work = DocumentInitializer(
            database=extra,
            options=InitOptions(),
            server_info=ServerInfo(),
        )
        await stale_work.init_document_collection(SensorReading)

        options = await collection_options(extra, "SensorReading")
        assert options["timeseries"]["timeField"] == "recorded_at"


async def test_add_database_refuses_existing_plain_collection_for_time_series(
    database,
):
    async with scratch_database("ts_plain") as extra:
        await init_beanie(database=database, document_models=[SensorReading])
        await extra.create_collection("SensorReading")
        with pytest.raises(InitError, match="time series") as caught:
            await add_database(extra, document_models=[SensorReading])

        assert caught.value.beanie_hint


# InitOptions defaults and flags


def test_init_options_are_frozen_with_defaults():
    options = InitOptions()
    assert options.skip_indexes is False
    assert options.skip_search_indexes is False
    assert options.allow_index_dropping is False
    assert options.fast_start is False
    assert options.strict_settings is True
    assert options.search_index_poll_interval == 2.0
    assert options.search_index_timeout == 300.0
    with pytest.raises(dataclasses.FrozenInstanceError):
        options.fast_start = True


def test_fast_start_implies_no_indexes_and_no_search_indexes():
    fast = InitOptions(fast_start=True)
    assert fast.no_indexes
    assert fast.no_search_indexes
    only_indexes = InitOptions(skip_indexes=True)
    assert only_indexes.no_indexes
    assert not only_indexes.no_search_indexes


def test_document_initializer_reads_flags_from_init_options(database):
    options = InitOptions(fast_start=True, strict_settings=False)
    work = DocumentInitializer(
        database=database, options=options, server_info=ServerInfo()
    )
    assert work.options is options
    assert work.skip_indexes
    assert work.skip_search_indexes
    assert work.strict_settings is False


# Search index database routing


async def test_search_indexes_are_reconciled_on_the_target_database():
    await require_plain_server()
    first_log = CommandLog()
    second_log = CommandLog()
    async with (
        scratch_database("search_first", listeners=[first_log]) as first,
        scratch_database("search_second", listeners=[second_log]) as second,
    ):
        await init_beanie(
            database=first,
            document_models=[SearchableArticle],
            skip_search_indexes=True,
        )
        first_log.clear()
        second_log.clear()

        with pytest.raises(
            SearchNotSupportedError, match="SearchableArticle"
        ) as caught:
            await add_database(
                second,
                document_models=[SearchableArticle],
                skip_indexes=True,
            )

        assert "Atlas Search" in str(caught.value)
        assert caught.value.beanie_hint
        assert first_log.names == []
        search_commands = [
            command
            for command in second_log.commands
            if command.get("aggregate") == "SearchableArticle"
        ]
        assert search_commands
