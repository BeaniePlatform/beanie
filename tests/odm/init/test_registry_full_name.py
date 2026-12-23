"""Registry full-name resolution for string `Link` targets: a string link
finds its class by full `module.ClassName` path, bare names resolve when
unambiguous, and two classes sharing a short name in one `init_beanie` call
are refused with `InitError`."""

import pytest

from beanie import Document, init_beanie
from beanie._odm.binding import link_fields_of
from beanie.exceptions import InitError
from beanie.fields import Link
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


def _make_zoo_cat(module_name: str, collection_name: str) -> type[Document]:
    class Cat(Document):
        __module__ = module_name
        __qualname__ = "Cat"
        label: str = ""

        class Settings:
            __module__ = module_name
            __qualname__ = "Cat.Settings"
            name = collection_name

    return Cat


def _target_of(owner: type[Document]) -> type[Document]:
    return link_fields_of(owner)["cat"].document_class


@pytest.fixture
async def database():
    async with scratch_database("registry_full_name") as database:
        yield database


async def test_the_full_name_of_a_link_finds_the_class(database):
    only = _make_zoo_cat("zoo_alpha", "cat_full")
    target = "zoo_alpha.Cat"

    class FullNameOwner(Document):
        cat: Link[target]

        class Settings:
            name = "owner_full"

    result = await init_beanie(
        database=database, document_models=[only, FullNameOwner]
    )
    try:
        assert _target_of(FullNameOwner) is only
    finally:
        await result.close()


async def test_a_bare_name_of_one_class_still_works(database):
    only = _make_zoo_cat("zoo_alpha", "cat_one")
    target = "Cat"

    class BareNameOwner(Document):
        cat: Link[target]

        class Settings:
            name = "owner_one"

    result = await init_beanie(
        database=database, document_models=[only, BareNameOwner]
    )
    try:
        assert _target_of(BareNameOwner) is only
    finally:
        await result.close()


async def test_the_full_name_picks_its_class_after_another_init_took_the_bare_name(
    database,
):
    first = _make_zoo_cat("zoo_alpha", "cat_first")
    first_result = await init_beanie(
        database=database, document_models=[first]
    )
    second = _make_zoo_cat("zoo_beta", "cat_second")
    second_result = await init_beanie(
        database=database, document_models=[second]
    )

    target = "zoo_alpha.Cat"

    class LateOwner(Document):
        cat: Link[target]

        class Settings:
            name = "owner_late"

    late_result = await init_beanie(
        database=database, document_models=[LateOwner, first]
    )
    try:
        assert _target_of(LateOwner) is first
    finally:
        await late_result.close()
        await second_result.close()
        await first_result.close()


async def test_two_classes_of_one_name_in_one_init_stay_refused(database):
    first = _make_zoo_cat("zoo_alpha", "cat_conflict_alpha")
    second = _make_zoo_cat("zoo_beta", "cat_conflict_beta")
    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=[first, second])
    message = str(caught.value)
    assert "zoo_alpha.Cat" in message
    assert "zoo_beta.Cat" in message
    assert "Rename" in caught.value.beanie_hint
