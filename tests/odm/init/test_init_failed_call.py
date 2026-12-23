"""docs/odm/init.md "Views": a call of `init_beanie` that fails (a changed
view, an error of a class, a failing extra database) leaves no half-configured
class. The classes it set up are put back as they were before the call; a
class that an earlier `init_beanie` holds stays as that call left it."""

import pytest

from beanie import Document, View, init_beanie
from beanie.exceptions import (
    CollectionNotInitializedError,
    LinkTargetNotListedError,
    SearchNotSupportedError,
    ViewChangedError,
    ViewNotInitializedError,
)
from beanie.fields import Link, SearchIndex
from tests.support.database import require_plain_server, scratch_database

pytestmark = pytest.mark.feature


class Product(Document):
    price: int = 0


class Shelf(Document):
    price: int = 0


class Cheapest(View):
    price: int

    class Settings:
        name = "other_pricey_products"
        source = Product
        pipeline = [{"$match": {"price": {"$gt": 5}}}]


def make_pricey_view(limit: int) -> type[View]:
    """The view `Pricey` stored with another limit: the same name, so the
    stored definition differs from the one of the class."""

    class Pricey(View):
        price: int

        class Settings:
            name = "pricey_products"
            source = Product
            pipeline = [{"$match": {"price": {"$gt": limit}}}]

    return Pricey


class Broken(Document):
    label: str = ""

    @classmethod
    async def custom_init(cls) -> None:
        raise RuntimeError("the init of this class fails")


@pytest.fixture
async def database():
    async with scratch_database("failed_call") as database:
        yield database


@pytest.fixture
async def extra():
    async with scratch_database("failed_call_extra") as extra:
        yield extra


async def store_view(database, limit: int) -> type[View]:
    stored = make_pricey_view(limit)
    await init_beanie(database=database, document_models=[Product, stored])
    return stored


async def test_a_view_that_failed_to_init_is_not_set_up(database):
    await store_view(database, 5)
    changed = make_pricey_view(2)

    with pytest.raises(ViewChangedError):
        await init_beanie(
            database=database, document_models=[Product, changed]
        )

    with pytest.raises(ViewNotInitializedError):
        changed.beanie_model.settings


async def test_a_class_set_up_before_the_failure_is_put_back(database):
    await store_view(database, 5)
    changed = make_pricey_view(2)

    with pytest.raises(ViewChangedError):
        await init_beanie(
            database=database, document_models=[Shelf, Product, changed]
        )

    with pytest.raises(CollectionNotInitializedError) as caught:
        Shelf.get_pymongo_collection()
    assert "init_beanie" in caught.value.beanie_hint


async def test_a_view_set_up_before_the_failing_one_is_put_back(database):
    await store_view(database, 5)
    changed = make_pricey_view(2)

    with pytest.raises(ViewChangedError):
        await init_beanie(
            database=database, document_models=[Product, Cheapest, changed]
        )

    with pytest.raises(ViewNotInitializedError):
        Cheapest.beanie_model.settings


async def test_a_failure_while_the_extra_databases_are_set_up_puts_back(
    database, extra
):
    await init_beanie(
        database=extra, document_models=[Product, make_pricey_view(5)]
    )
    changed = make_pricey_view(2)

    with pytest.raises(ViewChangedError):
        await init_beanie(
            database=database,
            document_models=[Shelf, Product, changed],
            databases=[extra],
        )

    with pytest.raises(CollectionNotInitializedError):
        Shelf.get_pymongo_collection()
    with pytest.raises(ViewNotInitializedError):
        changed.beanie_model.settings


async def test_a_class_of_an_earlier_successful_call_stays_usable_in_its_database(
    database, extra
):
    stored_in_extra = await init_beanie(
        database=extra, document_models=[Product, make_pricey_view(5)]
    )
    await stored_in_extra.close()
    stored = make_pricey_view(5)
    earlier = await init_beanie(
        database=database, document_models=[Product, stored]
    )

    with pytest.raises(ViewChangedError):
        await init_beanie(
            database=extra,
            document_models=[Product, make_pricey_view(2)],
        )

    await Product(price=9).insert()
    assert Product.get_pymongo_collection().database.name == database.name
    assert await Product.find_all().count() == 1
    assert (
        await database[Product.get_pymongo_collection().name].count_documents(
            {}
        )
        == 1
    )
    assert stored.get_pymongo_collection().database.name == database.name
    assert await stored.find_all().count() == 1
    assert (
        await extra[Product.get_pymongo_collection().name].count_documents({})
        == 0
    )
    await earlier.close()


async def test_a_class_that_an_earlier_call_holds_stays_set_up_for_its_database(
    database, extra
):
    earlier = await init_beanie(database=database, document_models=[Shelf])

    with pytest.raises(RuntimeError):
        await init_beanie(database=extra, document_models=[Shelf, Broken])

    await Shelf(price=3).insert()
    assert Shelf.get_pymongo_collection().database.name == database.name
    assert await Shelf.find_all().count() == 1
    assert (
        await database[Shelf.get_pymongo_collection().name].count_documents({})
        == 1
    )
    assert (
        await extra[Shelf.get_pymongo_collection().name].count_documents({})
        == 0
    )
    await earlier.close()


async def test_a_class_that_no_call_held_is_not_set_up_after_a_failed_call(
    database,
):
    with pytest.raises(RuntimeError, match="the init of this class fails"):
        await init_beanie(database=database, document_models=[Shelf, Broken])

    for model in (Shelf, Broken):
        with pytest.raises(CollectionNotInitializedError) as caught:
            model.get_pymongo_collection()
        assert "init_beanie" in caught.value.beanie_hint
    assert await database.list_collection_names() == []


async def test_a_class_that_was_closed_before_a_failed_call_stays_closed(
    database,
):
    first = await init_beanie(database=database, document_models=[Shelf])
    await first.close()

    with pytest.raises(RuntimeError):
        await init_beanie(database=database, document_models=[Shelf, Broken])

    with pytest.raises(CollectionNotInitializedError):
        Shelf.get_pymongo_collection()


class SoftArticle(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True
        use_cache = True


class SoftArticleWithSearch(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True
        use_cache = True
        search_indexes = [SearchIndex(name="text_index", dynamic=True)]


SOFT_ARTICLE_FIELDS = set(SoftArticle.model_fields)
SOFT_ARTICLE_WITH_SEARCH_FIELDS = set(SoftArticleWithSearch.model_fields)


async def test_a_failed_call_leaves_the_fields_of_the_class(database):
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await init_beanie(
                database=database, document_models=[SoftArticle, Broken]
            )
        assert set(SoftArticle.model_fields) == SOFT_ARTICLE_FIELDS
        with pytest.raises(CollectionNotInitializedError):
            SoftArticle.get_pymongo_collection()


async def test_a_failure_of_the_search_index_leaves_the_class_as_it_was(
    database,
):
    await require_plain_server()
    for _ in range(2):
        with pytest.raises(SearchNotSupportedError):
            await init_beanie(
                database=database, document_models=[SoftArticleWithSearch]
            )
        assert (
            set(SoftArticleWithSearch.model_fields)
            == SOFT_ARTICLE_WITH_SEARCH_FIELDS
        )
        with pytest.raises(CollectionNotInitializedError):
            SoftArticleWithSearch.get_pymongo_collection()


class Receipt(Document):
    label: str = ""

    class Settings:
        revision_key = "rev"


def aliases_of(model: type[Document]) -> dict[str, tuple[object, object]]:
    return {
        name: (info.alias, info.validation_alias)
        for name, info in model.model_fields.items()
    }


async def test_a_field_that_got_the_stored_key_as_alias_gets_it_back(database):
    """The set of names is the same after the failed call, but the revision
    field was copied with `rev` as its alias; the failed call puts the first
    back, and the validator of the class is made again with them."""
    before = aliases_of(Receipt)

    with pytest.raises(RuntimeError):
        await init_beanie(database=database, document_models=[Receipt, Broken])

    assert aliases_of(Receipt) == before
    assert Receipt.model_validate({"rev": "x"}).beanie_revision_id is None


def make_owner_of_a_missing_class(soft_delete: bool) -> type[Document]:
    """A class whose link names a class that nothing defines."""
    settings = type(
        "Settings",
        (),
        {"use_soft_delete": soft_delete, "__qualname__": "Owner.Settings"},
    )
    return type(
        "Owner",
        (Document,),
        {
            "__module__": __name__,
            "__qualname__": "Owner",
            "__annotations__": {"target": Link["NeverDefinedTarget"]},
            "Settings": settings,
        },
    )


@pytest.mark.parametrize("soft_delete", [True, False])
async def test_an_undefined_link_is_the_error_of_the_init_not_a_name_error(
    database, soft_delete
):
    owner = make_owner_of_a_missing_class(soft_delete)

    with pytest.raises(LinkTargetNotListedError):
        await init_beanie(database=database, document_models=[owner])
