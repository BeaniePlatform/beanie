"""Settings of an initialized Document or View are deeply immutable,
published atomically across threads during re-initialization, and refused
with a clear `BeanieError` before `init_beanie` runs."""

import sys
import threading

import pytest

from beanie import Document, View, init_beanie
from beanie.database import Database, add_database
from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    UsageError,
    ViewNotInitializedError,
)
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

DEFAULT_STORED_KEYS = ("_revision_id", "_deleted_at")
V2_STORED_KEYS = ("revision_id", "deleted_at")


class Shelf(Document):
    label: str = ""

    class Settings:
        name = "shelves"
        use_revision = True


class Gizmo(Document):
    label: str = ""

    class Settings:
        name = "gizmos"


class GizmoView(View):
    label: str = ""

    class Settings:
        source = Gizmo
        pipeline = [{"$match": {}}]
        name = "gizmo_view"


class CategoryRoot(Document):
    class Settings:
        name = "categories"
        is_root = True


class Widget(Document):
    label: str = ""
    price: int = 0

    class Settings:
        name = "deep_widgets"
        projection = {"label": 1, "price": 1}


class NestedProjectionWidget(Document):
    label: str = ""

    class Settings:
        name = "deep_nested_widgets"
        projection = {"label": 1, "details": {"tier": 1}}


class WidgetView(View):
    label: str = ""
    price: int = 0

    class Settings:
        source = Widget
        name = "deep_widget_view"
        pipeline = [{"$match": {"price": {"$gt": 1, "$nin": [0]}}}]


class Part(Document):
    number: int = 0

    class Settings:
        name = "parts"
        use_revision = True
        use_soft_delete = True


class UnboundDocument(Document):
    quantity: int = 0


class UnboundView(View):
    quantity: int = 0

    class Settings:
        source = "unbound_source"
        pipeline = []


class SettingsReader(threading.Thread):
    """Reads `Part` settings in a loop and records any inconsistent state."""

    def __init__(self, stop: threading.Event) -> None:
        super().__init__(daemon=True)
        self.stop = stop
        self.reads = 0
        self.seen: list[str] = []

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                settings = Part.beanie_model.settings
                keys = (settings.revision_key, settings.deleted_key)
                if keys not in (DEFAULT_STORED_KEYS, V2_STORED_KEYS):
                    self.seen.append(f"mixed keys {keys}")
                elif (keys == V2_STORED_KEYS) is not settings.v2_compatibility:
                    self.seen.append(
                        f"flag {settings.v2_compatibility} with keys {keys}"
                    )
                if Part.beanie_model.pymongo_collection().name != "parts":
                    self.seen.append("wrong collection")
            except BeanieError as error:
                self.seen.append(f"{type(error).__name__}: {error.message}")
            self.reads += 1


@pytest.fixture
async def shelf_database():
    async with scratch_database("settings_immutable") as database:
        result = await init_beanie(database=database, document_models=[Shelf])
        try:
            yield database
        finally:
            await result.close()


@pytest.fixture
async def view_and_root_database():
    async with scratch_database("settings_view_root") as database:
        result = await init_beanie(
            database=database,
            document_models=[Gizmo, GizmoView, CategoryRoot],
        )
        try:
            yield database
        finally:
            await result.close()


@pytest.fixture
async def widget_database():
    async with scratch_database("settings_deep_freeze") as database:
        result = await init_beanie(
            database=database,
            document_models=[Widget, NestedProjectionWidget, WidgetView],
        )
        try:
            await Widget(label="cheap", price=1).insert()
            await Widget(label="dear", price=5).insert()
            yield database
        finally:
            await result.close()


@pytest.fixture
async def second_database():
    async with scratch_database("settings_deep_freeze_other") as database:
        yield database


@pytest.fixture
def quick_switching():
    """Switch threads frequently so any half-built state would surface."""
    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(before)


@pytest.mark.parametrize(
    "field,value",
    [("name", "other"), ("use_revision", False)],
)
def test_a_setting_cannot_be_changed_after_init(shelf_database, field, value):
    settings = Shelf.beanie_model.settings
    before = getattr(settings, field)
    with pytest.raises(UsageError) as caught:
        setattr(settings, field, value)
    assert caught.value.beanie_code == "settings_frozen"
    assert "init_beanie" in caught.value.beanie_hint
    assert getattr(settings, field) == before
    assert Shelf.beanie_model.collection_name == "shelves"


def test_the_settings_of_a_view_cannot_be_changed_after_init(
    view_and_root_database,
):
    settings = GizmoView.beanie_model.settings
    with pytest.raises(UsageError) as caught:
        settings.name = "other"
    assert caught.value.beanie_code == "settings_frozen"
    assert settings.name == "gizmo_view"


def test_the_settings_of_an_empty_root_cannot_be_changed_after_init(
    view_and_root_database,
):
    settings = CategoryRoot.beanie_model.settings
    with pytest.raises(UsageError) as caught:
        settings.name = "other"
    assert caught.value.beanie_code == "settings_frozen"
    assert settings.name == "categories"


def test_a_dict_inside_a_list_of_the_settings_is_fixed(widget_database):
    pipeline = WidgetView.beanie_model.settings.pipeline
    with pytest.raises(TypeError):
        pipeline[0]["$match"] = {}
    with pytest.raises(TypeError):
        pipeline[0]["$match"]["price"]["$gt"] = 0
    with pytest.raises(TypeError):
        pipeline[0]["$match"]["price"]["$nin"].append(3)
    assert pipeline == [{"$match": {"price": {"$gt": 1, "$nin": [0]}}}]


def test_a_dict_inside_a_dict_of_the_settings_is_fixed(widget_database):
    projection = NestedProjectionWidget.beanie_model.settings.projection
    assert projection is not None
    with pytest.raises(TypeError):
        projection["extra"] = 1
    with pytest.raises(TypeError):
        projection["details"]["tier"] = 2
    assert projection == {"label": 1, "details": {"tier": 1}}


async def test_the_driver_takes_the_frozen_settings(widget_database):
    """A frozen projection and a frozen pipeline are accepted by MongoDB."""
    found = await Widget.find_all().sort("price").to_list()
    assert [widget.label for widget in found] == ["cheap", "dear"]
    viewed = await WidgetView.find_all().to_list()
    assert [widget.label for widget in viewed] == ["dear"]
    counted = await WidgetView.aggregate(
        [{"$group": {"_id": None, "n": {"$sum": 1}}}]
    ).to_list()
    assert counted == [{"_id": None, "n": 1}]


async def test_a_view_is_made_in_another_database_from_the_frozen_pipeline(
    widget_database, second_database
):
    await add_database(second_database, document_models=[Widget, WidgetView])
    async with Database(second_database):
        await Widget(label="in other", price=9).insert()
        viewed = await WidgetView.find_all().to_list()
    assert [widget.label for widget in viewed] == ["in other"]


async def test_a_reader_never_sees_a_class_that_is_half_set_up(
    quick_switching,
):
    async with scratch_database("settings_threads") as database:
        result = await init_beanie(database=database, document_models=[Part])
        stop = threading.Event()
        readers = [SettingsReader(stop) for _ in range(4)]
        for reader in readers:
            reader.start()
        try:
            for turn in range(150):
                result = await init_beanie(
                    database=database,
                    document_models=[Part],
                    v2_compatibility=bool(turn % 2),
                    skip_indexes=True,
                )
        finally:
            stop.set()
            for reader in readers:
                reader.join(timeout=10)
            await result.close()
        assert sum(reader.reads for reader in readers) > 1000
        assert [odd for reader in readers for odd in reader.seen][:5] == []


def test_an_uninitialized_document_raises_collection_not_initialized():
    with pytest.raises(CollectionNotInitializedError) as caught:
        UnboundDocument.beanie_model.settings
    assert "init_beanie" in caught.value.beanie_hint


def test_an_uninitialized_view_raises_view_not_initialized():
    with pytest.raises(ViewNotInitializedError) as caught:
        UnboundView.beanie_model.settings
    assert "init_beanie" in caught.value.beanie_hint


@pytest.mark.parametrize("model", [UnboundDocument, UnboundView])
def test_uninitialized_settings_errors_are_beanie_errors(model):
    with pytest.raises(BeanieError):
        model.beanie_model.settings
