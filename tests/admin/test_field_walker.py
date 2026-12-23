"""Unit tests for the field walker of the panel."""

from __future__ import annotations

from typing import Annotated

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import ModelAdminError
from beanie.fields import FileRule, StoredFile
from beanie.platform.admin._models import field_at
from beanie.platform.admin._stored_files import declares_file

pytestmark = pytest.mark.unit


class DeskPart(BaseModel):
    code: str = Field(alias="c")


class Desk(Document):
    label: str = Field(alias="l")
    part: DeskPart
    scan: Annotated[StoredFile, FileRule(max_size=10)] = Field(
        default=StoredFile(), alias="s"
    )

    class Settings:
        name = "fw_desks"


def test_a_path_is_read_by_python_names_or_stored_names() -> None:
    assert field_at(Desk, "label").path == "l"
    assert field_at(Desk, "l").path == "l"
    assert field_at(Desk, "part.code").path == "part.c"
    assert field_at(Desk, "part.c").path == "part.c"


def test_a_stored_only_walk_refuses_the_python_name_of_an_aliased_field() -> (
    None
):
    assert field_at(Desk, "part.c", stored_only=True).path == "part.c"
    with pytest.raises(ModelAdminError, match="'label' is not a field"):
        field_at(Desk, "label", stored_only=True)


def test_a_below_a_sub_model_path_that_does_not_exist_is_refused() -> None:
    with pytest.raises(ModelAdminError, match="no sub field"):
        field_at(Desk, "label.deeper")


def test_a_file_is_declared_at_its_stored_key_only() -> None:
    assert declares_file(Desk, "s") is True
    assert declares_file(Desk, "scan") is False
    assert declares_file(Desk, "nothing") is False
    assert declares_file(Desk, "part.c") is False
