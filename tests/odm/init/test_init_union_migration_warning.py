"""The UnionDoc -> is_root=True init migration warning also checks legacy rows
stored under the child's Settings.name alias, not only the plain class name
(row 1080 A / F39)."""

from typing import Any

import pytest
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature


@pytest.fixture
async def database():
    async with scratch_database("union_migration_warning") as database:
        yield database


async def test_warns_when_legacy_rows_use_child_settings_name_alias(database):
    class Shape(Document):
        class Settings:
            is_root = True
            name = "shapes_alias_warn"

    class Circle(Shape):
        radius: int = 1

        class Settings:
            name = "circle"

    class Square(Shape):
        side: int = 1

        class Settings:
            name = "square"
            class_value = "square"

    class Triangle(Shape):
        sides: int = 3

        class Settings:
            name = "triangle"

    class Diamond(Shape):
        sides: int = 4

        class Settings:
            name = "Diamond"

    await database["shapes_alias_warn"].insert_many(
        [
            {"_class_id": "circle", "radius": 5},
            {"_class_id": "square", "side": 4},
            {"_class_id": "Shape.Triangle", "sides": 3},
            {"_class_id": "Shape.Diamond", "sides": 4},
        ]
    )

    with pytest.warns(UserWarning, match="class_value = 'circle'") as caught:
        await init_beanie(
            database=database,
            document_models=[Shape, Circle, Square, Triangle, Diamond],
        )

    messages = [
        str(record.message)
        for record in caught
        if issubclass(record.category, UserWarning)
    ]
    assert len(messages) == 1
    assert "circle" in messages[0]
    assert "_class_id" in messages[0]
    assert "Shape.Circle" in messages[0]
    assert "class_value = 'circle'" in messages[0]

    # A second init on the same database does not repeat the warning
    await init_beanie(
        database=database,
        document_models=[Shape, Circle, Square, Triangle, Diamond],
    )


async def test_warns_for_alias_with_custom_class_key(database):
    class Shape(Document):
        class Settings:
            is_root = True
            name = "shapes_custom_key_warn"
            class_key = "kind"

    class Circle(Shape):
        radius: int = 1

        class Settings:
            name = "circle"

    await database["shapes_custom_key_warn"].insert_one(
        {"kind": "circle", "radius": 3}
    )

    with pytest.warns(
        UserWarning, match="class_value = '(circle|Circle)'"
    ) as caught:
        await init_beanie(database=database, document_models=[Shape, Circle])

    messages = [
        str(record.message)
        for record in caught
        if issubclass(record.category, UserWarning)
    ]
    assert len(messages) == 1
    assert "circle" in messages[0]
    assert "kind" in messages[0]
    assert "class_value = 'circle'" in messages[0]


async def test_warns_for_both_alias_and_plain_class_name_when_both_exist(
    database,
):
    class Shape(Document):
        class Settings:
            is_root = True
            name = "shapes_both_warn"

    class Circle(Shape):
        radius: int = 1

        class Settings:
            name = "circle"

    await database["shapes_both_warn"].insert_many(
        [
            {"_class_id": "circle", "radius": 2},
            {"_class_id": "Circle", "radius": 4},
        ]
    )

    with pytest.warns(
        UserWarning, match="class_value = '(circle|Circle)'"
    ) as caught:
        await init_beanie(database=database, document_models=[Shape, Circle])

    messages = [
        str(record.message)
        for record in caught
        if issubclass(record.category, UserWarning)
    ]
    assert any("class_value = 'circle'" in msg for msg in messages)
    assert any("class_value = 'Circle'" in msg for msg in messages)


async def test_migration_probe_ignores_pymongo_error_during_init():
    class Shape(Document):
        class Settings:
            is_root = True
            name = "shapes_failpoint_warn"

    class Circle(Shape):
        radius: int = 1

        class Settings:
            name = "circle"

    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    )
    database = client[unique_database_name("union_migration_failpoint")]
    try:
        async with failpoint(
            client,
            data={"failCommands": ["find"], "errorCode": 50},
        ):
            await init_beanie(
                database=database, document_models=[Shape, Circle]
            )
        assert Circle.beanie_model.collection_name == "shapes_failpoint_warn"
    finally:
        await client.drop_database(database.name)
        await client.close()
