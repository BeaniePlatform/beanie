"""Error context (database and collection) for errors raised during init_beanie
and add_database, both inside init_class and outside it.
"""

from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pymongo
import pytest

from beanie import Document, View
from beanie._odm.utils.error_context import in_database
from beanie._odm.utils.init.prepare import add_database
from beanie._odm.utils.init.server_info import check_server_version
from beanie.database import Database
from beanie.exceptions import (
    BeanieError,
    ExternalError,
    InitError,
    ModelError,
    MongoDBVersionError,
)
from tests.support.database import (
    dsn_with_database,
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.servers import LOCALHOST, closed_url

pytestmark = pytest.mark.feature


def _server_without_database() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def _bad_port_dsn() -> str:
    parts = urlsplit(server_dsn())
    host = parts.hostname or LOCALHOST
    return urlunsplit((parts.scheme, f"{host}:notaport", "/shop", "", ""))


class UnknownSettingDocument(Document):
    class Settings:
        no_such_setting = 1


class RemovedUnionDocument(Document):
    class Settings:
        union_doc = object


class FailingHookDocument(Document):
    @classmethod
    async def custom_init(cls) -> None:
        raise InitError("the hook refused", hint="Fix the hook.")

    class Settings:
        name = "init_ctx_hook"


class NonBeanieHookDocument(Document):
    @classmethod
    async def custom_init(cls) -> None:
        raise ZeroDivisionError("not a Beanie error")


class LegacyCollectionView(View):
    amount: int = 0

    class Settings:
        source = UnknownSettingDocument
        pipeline = []

    class Collection:
        name = "init_ctx_old"


class CatalogEntry(Document):
    class Settings:
        name = "init_ctx_catalog"


def _duplicate_name_catalog() -> type[Document]:
    class CatalogEntry(Document):
        class Settings:
            name = "init_ctx_catalog_other"

    return CatalogEntry


class ClashingCatalogView(View):
    class Settings:
        source = CatalogEntry
        name = "init_ctx_catalog"
        pipeline: list[dict[str, Any]] = []


class IndexedCatalogEntry(Document):
    code: str = ""

    class Settings:
        name = "init_ctx_indexed"
        indexes = [pymongo.IndexModel([("code", 1)], name="code_idx")]


def _make_filtered_view(threshold: int) -> type[View]:
    class FilteredCatalogView(View):
        amount: int

        class Settings:
            name = "init_ctx_filtered_view"
            source = CatalogEntry
            pipeline = [{"$match": {"amount": {"$gt": threshold}}}]

    return FilteredCatalogView


class PlainCatalogView(View):
    class Settings:
        source = CatalogEntry
        pipeline: list[dict[str, Any]] = []


class PlainObject:
    """Neither a Document nor a View."""


INIT_CLASS_CASES: dict[
    str, tuple[list[type[Any]], type[BeanieError], str, str]
] = {
    "model_error": (
        [UnknownSettingDocument],
        ModelError,
        "UnknownSettingDocument.Settings has attributes Beanie does not know: "
        "'no_such_setting'. To keep attributes of your own in Settings, call "
        "init_beanie(..., strict_settings=False).",
        "Rename or remove the attribute, or call "
        "init_beanie(..., strict_settings=False).",
    ),
    "init_error": (
        [RemovedUnionDocument],
        InitError,
        "RemovedUnionDocument: the Settings key 'union_doc' was removed. "
        "UnionDoc was removed: declare an empty root class with "
        "Settings.is_root = True and let each member class inherit it (class "
        "Shape(Document): class Settings: name = 'shapes'; is_root = True). "
        "Give each member Settings.class_value = its old alias (its Beanie 2 "
        "Settings.name, or its class name), or its old rows are not found. "
        "Read all members with Shape.find(with_children=True)",
        "Make an empty root class with Settings.is_root = True and let each "
        "member class inherit it.",
    ),
    "view_removed_collection": (
        [LegacyCollectionView],
        ModelError,
        "LegacyCollectionView: the inner class Collection was removed in "
        "Beanie 3, a class with it cannot be used",
        "Write class Settings instead of the class Collection, for "
        "example class Settings: name = 'collection_name'.",
    ),
}


@pytest.mark.parametrize("case", sorted(INIT_CLASS_CASES))
async def test_init_class_error_names_the_database(case: str) -> None:
    models, error_class, text, hint = INIT_CLASS_CASES[case]
    async with scratch_database("init_cls") as database:
        with pytest.raises(error_class) as caught:
            await init_on(database, *models)
        assert caught.value.database == database.name
        assert caught.value.collection is None
        assert str(caught.value) == text
        assert caught.value.beanie_hint == hint


async def test_init_error_after_binding_names_database_and_collection() -> (
    None
):
    async with scratch_database("init_hook") as database:
        with pytest.raises(InitError) as caught:
            await init_on(database, FailingHookDocument)
        assert caught.value.database == database.name
        assert caught.value.collection == "init_ctx_hook"
        assert str(caught.value) == "the hook refused"
        assert caught.value.beanie_hint == "Fix the hook."


async def test_non_beanie_error_in_custom_init_passes_through() -> None:
    async with scratch_database("init_pass") as database:
        with pytest.raises(ZeroDivisionError) as caught:
            await init_on(database, NonBeanieHookDocument)
        assert str(caught.value) == "not a Beanie error"
        assert not hasattr(caught.value, "database")


OUTSIDE_CASES: dict[str, tuple[Any, str | None, str | None]] = {
    "no_models": (
        lambda db: init_on(db),
        "document_models must name at least one class",
        "Pass the classes the database is for: init_beanie(db, "
        "document_models=[Product, Order]).",
    ),
    "item_is_no_model": (
        lambda db: init_on(db, 5),
        "5 is not a Document or View class or a dotted path to one",
        "Pass the class itself, or its dotted path as text, for example "
        "'myapp.models.User'.",
    ),
    "same_class_name": (
        lambda db: init_on(db, CatalogEntry, _duplicate_name_catalog()),
        None,
        "Rename one of the two classes.",
    ),
    "view_name_clash": (
        lambda db: init_on(db, CatalogEntry, ClashingCatalogView),
        "CatalogEntry and ClashingCatalogView both use the collection name "
        "'init_ctx_catalog', and at least one of them is a view. A view "
        "needs a name of its own, and two views with one name must have the "
        "same source and pipeline.",
        "Give one of them another Settings.name.",
    ),
    "fast_start_with_databases": (
        lambda db: init_on(
            db,
            CatalogEntry,
            fast_start=True,
            databases=[db.client[unique_database_name("extra")]],
        ),
        "fast_start=True makes no call to the server, and the extra "
        "databases of databases= would be read and get their indexes. The "
        "two cannot be given together.",
        "Prepare the extra databases in another step with add_database() "
        "(it talks to the server), or leave fast_start off.",
    ),
    "extra_string_without_name": (
        lambda db: init_on(
            db,
            CatalogEntry,
            connection_strings=[_server_without_database()],
        ),
        None,
        None,
    ),
}


@pytest.mark.parametrize("case", sorted(OUTSIDE_CASES))
async def test_init_error_outside_init_class_names_the_database(
    case: str,
) -> None:
    call, text, hint = OUTSIDE_CASES[case]
    async with scratch_database("init_out") as database:
        with pytest.raises(BeanieError) as caught:
            await call(database)
        error = caught.value
        assert error.database == database.name
        assert error.collection is None
        if text is not None:
            assert str(error) == text
        if hint is not None:
            assert error.beanie_hint == hint


async def test_extra_connection_string_without_name_text_and_hint() -> None:
    async with scratch_database("init_no_db_name") as database:
        with pytest.raises(BeanieError) as caught:
            await init_on(
                database,
                CatalogEntry,
                connection_strings=[_server_without_database()],
            )
        error = caught.value
        assert error.database == database.name
        assert error.collection is None
        assert str(error).startswith(
            "every connection string in connection_strings must contain the "
            "database name, for example "
        )
        assert str(error).endswith("/shop")
        assert error.beanie_hint is not None
        assert error.beanie_hint.startswith(
            "Add the database name to the string, for example "
        )
        assert error.beanie_hint.endswith("/shop`.")


async def test_two_classes_with_one_name_text_and_database() -> None:
    async with scratch_database("init_dup") as database:
        with pytest.raises(BeanieError) as caught:
            await init_on(database, CatalogEntry, _duplicate_name_catalog())
        assert str(caught.value).startswith(
            "two classes are named 'CatalogEntry': "
        )
        assert (
            "A class name must be unique among the models of one init_beanie"
            in str(caught.value)
        )
        assert caught.value.database == database.name


async def test_no_database_is_named_when_none_is_given() -> None:
    none_db: Any = None
    with pytest.raises(BeanieError) as caught:
        await init_on(none_db, CatalogEntry)
    error = caught.value
    assert str(error) == (
        "give either database or connection_string to init_beanie, not none "
        "and not both"
    )
    assert error.beanie_hint == (
        "Pass database=... or connection_string=..., one of them."
    )
    assert error.database is None
    assert error.collection is None


async def test_connection_string_without_database_name_names_none() -> None:
    none_db: Any = None
    with pytest.raises(InitError) as caught:
        await init_on(
            none_db,
            CatalogEntry,
            connection_string=_server_without_database(),
        )
    error = caught.value
    assert error.database is None
    assert "database name" in str(error)
    assert error.beanie_hint is not None
    assert "Put the database name after the host" in error.beanie_hint


async def test_class_bound_to_earlier_database_names_the_new_one() -> None:
    class ReboundDocument(Document):
        class Settings:
            no_such_setting = 1

    async with (
        scratch_database("init_first") as first,
        scratch_database("init_second") as second,
    ):
        await init_on(first, ReboundDocument, strict_settings=False)
        with pytest.raises(ModelError) as caught:
            await init_on(second, ReboundDocument)
        error = caught.value
        assert error.database == second.name
        assert (
            str(error)
            == "ReboundDocument.Settings has attributes Beanie does not know: "
            "'no_such_setting'. To keep attributes of your own in Settings, "
            "call init_beanie(..., strict_settings=False)."
        )
        assert error.beanie_hint == (
            "Rename or remove the attribute, or call "
            "init_beanie(..., strict_settings=False)."
        )


async def test_database_of_connection_string_is_named_before_server_call() -> (
    None
):
    none_db: Any = None
    db_name = unique_database_name("init_dsn")
    with pytest.raises(BeanieError) as caught:
        await init_on(
            none_db,
            connection_string=dsn_with_database(db_name),
        )
    assert caught.value.database == db_name
    assert str(caught.value) == "document_models must name at least one class"


def test_server_version_check_takes_minimum_and_refuses_below() -> None:
    assert check_server_version("7.0.1", 6) == 7
    assert check_server_version("7.0.0", 7) == 7
    with pytest.raises(MongoDBVersionError) as caught:
        check_server_version("7.0.1", 99)
    assert str(caught.value) == (
        "Beanie 3 needs MongoDB 99.0 or newer, the server is 7.0.1"
    )
    assert caught.value.beanie_hint == "Use MongoDB 99 or newer."
    with pytest.raises(MongoDBVersionError):
        check_server_version("6.9.9", 7)


async def test_add_database_without_models_names_its_database() -> None:
    async with scratch_database("add_empty") as database:
        with pytest.raises(BeanieError) as caught:
            await add_database(database, document_models=[])
        error = caught.value
        assert error.database == database.name
        assert str(error) == "add_database() needs the models."
        assert error.beanie_hint == (
            "Pass the classes the database is for: add_database(db, "
            "document_models=[Product, Order])."
        )


async def test_extra_database_with_conflicting_index_names_itself() -> None:
    async with (
        scratch_database("init_main") as main_db,
        scratch_database("init_extra") as extra_db,
    ):
        await extra_db["init_ctx_indexed"].create_index(
            [("code", -1)], name="code_idx"
        )
        with pytest.raises(BeanieError) as caught:
            await init_on(main_db, IndexedCatalogEntry, databases=[extra_db])
        assert caught.value.database == extra_db.name
        assert str(caught.value) == (
            "the indexes ['code_idx'] of the collection 'init_ctx_indexed' "
            "cannot be created: the database holds an index with the same "
            "name and other options (code 86)"
        )


async def test_extra_connection_string_with_conflicting_index_names_its_db() -> (
    None
):
    async with (
        scratch_database("init_main_s") as main_db,
        scratch_database("init_extra_s") as extra_db,
    ):
        await extra_db["init_ctx_indexed"].create_index(
            [("code", -1)], name="code_idx"
        )
        with pytest.raises(BeanieError) as caught:
            await init_on(
                main_db,
                IndexedCatalogEntry,
                connection_strings=[dsn_with_database(extra_db.name)],
            )
        assert caught.value.database == extra_db.name


@pytest.mark.parametrize("uri", ["not a uri", _bad_port_dsn()])
async def test_unparseable_connection_string_keeps_check_order(
    uri: str,
) -> None:
    none_db: Any = None
    with pytest.raises(BeanieError) as caught:
        await init_on(none_db, connection_string=uri)
    assert str(caught.value) == "document_models must name at least one class"
    assert caught.value.database is None


async def test_add_database_view_conflict_names_database_and_collection() -> (
    None
):
    wide, narrow = _make_filtered_view(5), _make_filtered_view(2)
    async with (
        scratch_database("add_v_main") as main_db,
        scratch_database("add_v_other") as other_db,
        scratch_database("add_v_extra") as extra_db,
    ):
        await init_on(other_db, CatalogEntry, narrow)
        await init_on(main_db, CatalogEntry, wide, PlainCatalogView)
        await add_database(
            extra_db, document_models=[CatalogEntry, wide, PlainCatalogView]
        )
        with pytest.raises(BeanieError) as caught:
            await add_database(
                extra_db, document_models=[CatalogEntry, narrow]
            )
        assert caught.value.database == extra_db.name
        assert caught.value.collection == "init_ctx_filtered_view"


async def test_unreachable_server_names_the_database() -> None:
    db_name = unique_database_name("unreachable")
    client: pymongo.AsyncMongoClient[Any] = pymongo.AsyncMongoClient(
        closed_url("mongodb"), serverSelectionTimeoutMS=200
    )
    try:
        with pytest.raises(ExternalError) as caught:
            await init_on(client[db_name], CatalogEntry)
        error = caught.value
        assert isinstance(error, pymongo.errors.ServerSelectionTimeoutError)
        assert error.database == db_name
        assert error.collection is None
        assert "server" in str(error).lower()
        assert error.beanie_hint == (
            "Check that the server is running and that the address and "
            "the network are right."
        )
    finally:
        await client.close()


def test_in_database_leaves_foreign_errors_alone() -> None:
    def _raise_foreign() -> None:
        with in_database("shop"):
            raise ValueError("foreign")

    with pytest.raises(ValueError, match="foreign") as caught:
        _raise_foreign()
    assert not hasattr(caught.value, "database")


async def test_add_database_ignores_non_document_classes() -> None:
    async with (
        scratch_database("add_plain_main") as main_db,
        scratch_database("add_plain_extra") as extra_db,
    ):
        await init_on(main_db, CatalogEntry)
        await add_database(
            extra_db, document_models=[CatalogEntry, PlainObject]
        )
        async with Database(extra_db):
            saved = await CatalogEntry().insert()
            found = await CatalogEntry.get(saved.id)
            assert found is not None
            assert found.id == saved.id
