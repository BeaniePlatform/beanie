"""docs/odm/init.md "Choose the models": `document_models` is a list of
classes or dotted paths. A path that cannot be followed, or an item that is not
a class of Beanie, is an `InitError` that says what to do."""

import pytest

from beanie import Document, init_beanie
from beanie.exceptions import InitError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Note(Document):
    title: str = ""


@pytest.fixture
async def database():
    async with scratch_database("models") as database:
        yield database


async def test_a_model_can_be_given_as_a_dotted_path(database):
    result = await init_beanie(
        database=database, document_models=[f"{__name__}.Note"]
    )

    assert result.document_models == [Note]
    assert await Note.find_all().count() == 0


async def test_a_path_to_something_that_is_no_model_is_refused(database):
    with pytest.raises(InitError) as caught:
        await init_beanie(
            database=database, document_models=[f"{__name__}.NotAModel"]
        )

    assert "NotAModel" in str(caught.value)


async def test_the_models_must_be_given(database):
    with pytest.raises(InitError) as caught:
        await init_beanie(database=database)

    assert str(caught.value) == "document_models must be given to init_beanie"


async def test_a_path_whose_module_does_not_exist_keeps_the_import_error_as_its_cause(
    database,
):
    with pytest.raises(InitError, match="no_such_module") as caught:
        await init_beanie(
            database=database, document_models=["no_such_module.Note"]
        )

    assert isinstance(caught.value.__cause__, ModuleNotFoundError)
    assert caught.value.beanie_hint


async def test_a_path_whose_module_has_no_such_class_names_the_class(database):
    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=["os.Nope"])

    assert str(caught.value) == "'os' has no class called 'Nope'"
    assert (
        caught.value.beanie_hint
        == "Check the name 'Nope' in the model path 'os.Nope'."
    )


async def test_a_path_without_a_dot_says_how_a_path_looks(database):
    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=["Note"])

    assert (
        "doesn't have a '.' separating a module path from a class name"
        in str(caught.value)
    )
    assert "path.to.your.module.ModelClass" in str(caught.value)


class NotAModel:
    pass


@pytest.mark.parametrize(
    "item",
    [int, 5, NotAModel, None, Note(title="Milk")],
    ids=["int", "a number", "a class", "none", "a document object"],
)
async def test_an_item_that_is_not_a_class_of_beanie_is_refused_with_a_hint(
    database, item
):
    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=[Note, item])

    assert str(caught.value) == (
        f"{item!r} is not a Document or View class or a dotted path to one"
    )
    assert caught.value.beanie_hint == (
        "Pass the class itself, or its dotted path as text, "
        "for example 'myapp.models.User'."
    )
