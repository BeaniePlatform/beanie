"""docs/odm/init.md "Choose the models" ("`add_database()` reads its paths the
same way") and docs/odm/multiple-databases.md "Add a database": what
`add_database` refuses before it touches the server, and the order in which it
prepares the models it is given."""

import pytest
from pymongo import IndexModel

from beanie import Document, View, init_beanie
from beanie.database import add_database
from beanie.exceptions import InitError
from tests.support.commands import CommandLog
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Shape(Document):
    name: str = ""

    class Settings:
        is_root = True
        indexes = [IndexModel([("name", 1)], name="by_name")]


class Circle(Shape):
    radius: float = 0

    class Settings:
        indexes = [IndexModel([("radius", 1)], name="by_radius")]


class Ring(Circle):
    inner: float = 0

    class Settings:
        indexes = [IndexModel([("inner", 1)], name="by_inner")]


class RoundShapes(View):
    name: str = ""

    class Settings:
        source = Shape
        pipeline = [{"$match": {}}]


@pytest.fixture
async def database():
    async with scratch_database("add_database") as database:
        yield database


async def test_add_database_needs_models(database):
    with pytest.raises(InitError, match="needs the models"):
        await add_database(database, document_models=[])


async def test_a_model_path_that_cannot_be_imported_keeps_the_import_error_as_its_cause(
    database,
):
    with pytest.raises(InitError, match=r"no\.such\.module") as caught:
        await add_database(database, document_models=["no.such.module.Thing"])

    assert isinstance(caught.value.__cause__, ModuleNotFoundError)
    assert caught.value.beanie_hint


async def test_the_models_are_prepared_documents_first_and_a_parent_before_its_child(
    database,
):
    log = CommandLog()
    async with scratch_database("add_database_new", listeners=[log]) as new:
        main = await init_beanie(
            database=database,
            document_models=[Shape, Circle, Ring, RoundShapes],
        )

        await add_database(
            new, document_models=[RoundShapes, Ring, Shape, Circle]
        )

        await main.close()
    created_indexes = [
        index["name"]
        for command in log.commands
        if "createIndexes" in command
        for index in command["indexes"]
    ]
    steps = [name for name in log.names if name in {"createIndexes", "create"}]
    assert created_indexes == ["by_name", "by_radius", "by_inner"]
    assert steps == ["createIndexes"] * 3 + ["create"]
