"""docs/odm/indexes.md names dataclasses and `TypedDict`s as structures with
fields. The reference to a field inside one is a path like one inside a model:
`Warehouse.dock.city` is `dock.city`, and an unknown name has a suggestion."""

import dataclasses

import pytest
from typing_extensions import TypedDict

from beanie import Document
from beanie.exceptions import UnknownFieldError
from tests.support.database import init

pytestmark = pytest.mark.feature


@dataclasses.dataclass
class Dock:
    city: str = ""


class Pier(TypedDict):
    city: str


class Warehouse(Document):
    dock: Dock = Dock()


class Harbor(Document):
    pier: Pier


@pytest.mark.xfail(
    strict=True,
    raises=pytest.fail.Exception,
    reason="the field plan knows only pydantic models; a dataclass and a TypedDict field must be structures with fields for the plan too",
)
async def test_a_field_of_a_dataclass_and_of_a_typed_dict_has_a_path():
    async with init(Warehouse, Harbor):
        paths = {}
        for name, read in {
            "dataclass": lambda: str(Warehouse.dock.city),
            "typed dict": lambda: str(Harbor.pier.city),
        }.items():
            try:
                paths[name] = read()
            except UnknownFieldError as error:
                paths[name] = str(error)
        wrong = {
            name: path
            for name, path in paths.items()
            if path not in ("dock.city", "pier.city")
        }
        if wrong:
            pytest.fail(f"no path for a field in a structure: {wrong}")
        try:
            Warehouse.dock.nope
        except UnknownFieldError as error:
            if "did you mean" not in str(error):
                pytest.fail(f"no suggestion in {str(error)!r}")
        else:
            pytest.fail("an unknown name in a dataclass is not refused")
