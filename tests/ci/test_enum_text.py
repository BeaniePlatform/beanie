"""The public enums of Beanie are string enums: the text of a member is its value.

`str(DeleteRules.DELETE_LINKS)` is `"DELETE_LINKS"`, and so are the f-string
and the `%s` of the same member. Before 3.0 the enums were `(str, Enum)` and the
text was `"DeleteRules.DELETE_LINKS"`.
"""

import enum

import pytest

from beanie._modes import Mode
from beanie._odm.actions import ActionDirections, EventTypes, SkipActionsOn
from beanie._odm.cascade import CascadeKind, StepAction
from beanie._odm.enums import (
    InspectionStatuses,
    ModelType,
    OnError,
    ViewChange,
)
from beanie._odm.fields.link import (
    DeleteRules,
    LinkTypes,
    RestoreRules,
    WriteRules,
)
from beanie._odm.operators.find.geospatial import GeoWithinTypes
from beanie._odm.queries.update import UpdateResponse
from beanie._odm.settings.timeseries import Granularity
from beanie.documents import MergeStrategy
from beanie.migrations._models import RunningDirections
from beanie.queue._task import DependencyType, State

PUBLIC_ENUMS = [
    ActionDirections,
    CascadeKind,
    DeleteRules,
    DependencyType,
    EventTypes,
    GeoWithinTypes,
    Granularity,
    InspectionStatuses,
    LinkTypes,
    MergeStrategy,
    Mode,
    ModelType,
    OnError,
    RestoreRules,
    RunningDirections,
    SkipActionsOn,
    State,
    StepAction,
    UpdateResponse,
    ViewChange,
    WriteRules,
]

MEMBERS = [
    pytest.param(member, id=f"{type(member).__name__}.{member.name}")
    for enum_class in PUBLIC_ENUMS
    for member in enum_class
]


@pytest.mark.parametrize("enum_class", PUBLIC_ENUMS)
def test_a_public_enum_is_a_string_enum(enum_class):
    assert issubclass(enum_class, enum.StrEnum)


@pytest.mark.parametrize("member", MEMBERS)
def test_str_of_a_member_is_its_value(member):
    assert str(member) == member.value


@pytest.mark.parametrize("member", MEMBERS)
def test_format_of_a_member_is_its_value(member):
    assert f"{member}" == member.value
    assert format(member) == member.value


def test_the_example_of_the_change():
    assert str(DeleteRules.DELETE_LINKS) == "DELETE_LINKS"
    assert f"{WriteRules.WRITE}" == "WRITE"
    assert str(State.RUNNING) == "RUNNING"


@pytest.mark.parametrize("member", MEMBERS)
def test_a_member_still_equals_its_value_and_is_a_str(member: enum.StrEnum):
    assert member == member.value
    assert isinstance(member, str)
    assert hash(member) == hash(member.value)
