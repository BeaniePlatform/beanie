"""Unit tests for `find_path` and `get_path` in `beanie._odm.utils.typing`."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, Field

from beanie._odm.utils.typing import find_path, get_path

pytestmark = pytest.mark.unit


class InnerPart(BaseModel):
    value: int | None = None


class OuterItem(BaseModel):
    inner: InnerPart = InnerPart()
    renamed: str = Field(default="r", alias="storedName")


DOCUMENT: dict[str, Any] = {
    "branch": {"nested": {"leaf": 1}},
    "none": None,
    "zero": 0,
    "inner": {"empty": None},
}


@pytest.mark.parametrize(
    "path, found, value",
    [
        ("branch.nested.leaf", True, 1),
        ("branch.nested", True, {"leaf": 1}),
        ("zero", True, 0),
        ("none", True, None),
        ("inner.empty", True, None),
        ("branch.nested.missing", False, None),
        ("missing", False, None),
        ("missing.deeper", False, None),
        ("none.deeper", False, None),
        ("branch.nested.leaf.deeper", False, None),
    ],
)
def test_a_path_in_a_dict_says_whether_it_is_there_and_what_is_there(
    path: str, found: bool, value: Any
) -> None:
    assert find_path(DOCUMENT, path) == (found, value)
    assert get_path(DOCUMENT, path) == value


def test_a_path_through_a_model_is_followed_by_stored_names() -> None:
    model = OuterItem(inner=InnerPart(value=4))
    assert find_path(model, "inner.value") == (True, 4)
    assert find_path(model, "storedName") == (True, "r")
    assert find_path(model, "inner.nope") == (False, None)
