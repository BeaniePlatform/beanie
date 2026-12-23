"""docs/odm/init.md "Typos in Settings": `init_beanie` checks the `Settings`
class of every model. A name it has no setting for raises `ModelError` with a
suggestion; `strict_settings=False` ignores unknown names; a name that starts
with an underscore is never checked."""

import pytest

from beanie import Document, View, init_beanie
from beanie.exceptions import BeanieError, ModelError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Product(Document):
    title: str = ""


@pytest.fixture
async def database():
    async with scratch_database("strict") as database:
        yield database


async def test_a_typo_names_the_class_the_name_the_fix_and_the_way_out(
    database,
):
    class Typo(Document):
        title: str = ""

        class Settings:
            use_state_managment = True

    with pytest.raises(BeanieError) as caught:
        await init_beanie(database=database, document_models=[Typo])

    assert isinstance(caught.value, ModelError)
    assert str(caught.value) == (
        "Typo.Settings has attributes Beanie does not know: "
        "'use_state_managment'; did you mean 'use_state_management'? "
        "To keep attributes of your own in Settings, call "
        "init_beanie(..., strict_settings=False)."
    )
    assert caught.value.beanie_hint == (
        "Rename or remove the attribute, or call "
        "init_beanie(..., strict_settings=False)."
    )


async def test_every_unknown_name_is_listed_with_its_suggestion(database):
    class Typos(Document):
        title: str = ""

        class Settings:
            use_state_managment = True
            use_revison = True
            retries = 3

    with pytest.raises(ModelError) as caught:
        await init_beanie(database=database, document_models=[Typos])

    message = str(caught.value)
    assert (
        "'use_state_managment'; did you mean 'use_state_management'?"
        in message
    )
    assert "'use_revison'; did you mean 'use_revision'?" in message
    assert "'retries'" in message


async def test_a_name_of_your_own_is_refused_too(database):
    class Own(Document):
        title: str = ""

        class Settings:
            retries = 3

    with pytest.raises(ModelError, match="retries"):
        await init_beanie(database=database, document_models=[Own])


async def test_strict_settings_off_ignores_unknown_names(database):
    class Loose(Document):
        title: str = ""

        class Settings:
            use_state_managment = True
            retries = 3

    await init_beanie(
        database=database, document_models=[Loose], strict_settings=False
    )

    assert Loose.beanie_model.settings.use_state_management is False


async def test_known_settings_and_names_with_an_underscore_are_fine(database):
    class Fine(Document):
        title: str = ""

        class Settings:
            use_state_management = True
            use_revision = True
            _note = "private names are not checked"

    await init_beanie(database=database, document_models=[Fine])

    assert Fine.beanie_model.settings.use_state_management is True
    assert Fine.beanie_model.settings.use_revision is True


async def test_the_settings_of_a_parent_are_checked_for_its_child(database):
    class Base(Document):
        title: str = ""

        class Settings:
            use_state_managment = True

    class Child(Base):
        pass

    with pytest.raises(ModelError, match="use_state_managment"):
        await init_beanie(database=database, document_models=[Child])


async def test_the_settings_of_a_view_are_checked(database):
    class Typo(View):
        title: str = ""

        class Settings:
            source = Product
            pipeline = []
            use_cach = True

    with pytest.raises(ModelError, match="use_cach"):
        await init_beanie(database=database, document_models=[Product, Typo])


@pytest.mark.parametrize("flag", [True, False])
async def test_removed_single_root_inheritance_raises_model_error_with_is_root_hint(
    database, flag
):
    class LegacyRoot(Document):
        title: str = ""

        class Settings:
            single_root_inheritance = flag

    with pytest.raises(ModelError) as caught:
        await init_beanie(database=database, document_models=[LegacyRoot])

    message = str(caught.value)
    assert "single_root_inheritance" in message
    assert "is_root = True" in message
    assert "is_root = True" in caught.value.beanie_hint


async def test_removed_single_root_inheritance_ignored_when_strict_settings_false(
    database,
):
    class LegacyLooseRoot(Document):
        title: str = ""

        class Settings:
            single_root_inheritance = True

    await init_beanie(
        database=database,
        document_models=[LegacyLooseRoot],
        strict_settings=False,
    )
    assert not hasattr(
        LegacyLooseRoot.beanie_model.settings, "single_root_inheritance"
    )
