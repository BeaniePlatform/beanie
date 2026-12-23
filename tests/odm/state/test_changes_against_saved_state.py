"""`is_changed`, `has_changed` and `changes()` report what differs from the
saved state, nested names are dotted, a nested object is whole when
`state_management_replace_objects` is set, and `previous_changes()` reports
the last two snapshots."""

import pytest
from pydantic import BaseModel

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class ParcelDetail(BaseModel):
    count: int = 100
    text: str = "test"
    marks: list[int] = [1, 2, 3, 4, 5]


class Parcel(Document):
    weight: int
    volume: int
    detail: ParcelDetail

    class Settings:
        use_state_management = True


class ReplacingParcel(Document):
    weight: int
    volume: int
    detail: ParcelDetail

    class Settings:
        use_state_management = True
        state_management_replace_objects = True


class KeptParcel(Document):
    weight: int
    volume: int
    detail: ParcelDetail

    class Settings:
        use_state_management = True
        state_management_save_previous = True


@pytest.fixture
async def database():
    async with init(Parcel, ReplacingParcel, KeptParcel) as database:
        yield database


@pytest.fixture
async def parcel(database):
    return await Parcel(weight=5, volume=9, detail=ParcelDetail()).insert()


@pytest.fixture
async def replacing_parcel(database):
    return await ReplacingParcel(
        weight=5, volume=9, detail=ParcelDetail()
    ).insert()


@pytest.fixture
async def kept_parcel(database):
    return await KeptParcel(weight=5, volume=9, detail=ParcelDetail()).insert()


def test_is_changed_flips_true_after_a_field_is_mutated(parcel):
    assert parcel.beanie_state.is_changed is False

    parcel.weight = 77

    assert parcel.beanie_state.is_changed is True


def test_has_changed_flips_true_once_a_second_snapshot_differs_from_the_first(
    kept_parcel,
):
    assert kept_parcel.beanie_state.has_changed is False

    kept_parcel.weight = 77
    kept_parcel.beanie_state.snapshot()

    assert kept_parcel.beanie_state.has_changed is True


def test_nested_field_mutations_report_as_dotted_paths(parcel):
    parcel.detail.count = 555
    parcel.detail.text = "mutated"
    parcel.detail.marks.append(42)

    assert parcel.beanie_state.changes() == {
        "detail.count": 555,
        "detail.text": "mutated",
        "detail.marks": [1, 2, 3, 4, 5, 42],
    }

    parcel.beanie_state.snapshot()

    assert parcel.beanie_state.changes() == {}


def test_wholesale_reassignment_dropping_a_key_names_the_key_as_none(
    parcel,
):
    # `detail` originally has count/text/marks; the replacement dict is
    # missing "marks". The lost key is named by its dotted path with None,
    # after the names of the other changes.
    parcel.detail = {"count": 321, "text": "replaced"}

    assert parcel.beanie_state.changes() == {
        "detail.count": 321,
        "detail.text": "replaced",
        "detail.marks": None,
    }


def test_replace_objects_reports_the_whole_nested_object(
    replacing_parcel,
):
    replacing_parcel.detail.count = 888
    replacing_parcel.detail.text = "swapped"

    untouched_marks = list(replacing_parcel.detail.marks)
    assert replacing_parcel.beanie_state.changes() == {
        "detail": {"count": 888, "text": "swapped", "marks": untouched_marks}
    }


def test_replace_objects_with_a_dropped_key_also_reports_the_whole_object(
    replacing_parcel,
):
    # same dropped-key scenario as in the default mode, but with
    # state_management_replace_objects the top-level field is reported as one
    # value, so the dropped key is not a separate case here
    replacing_parcel.detail = {"count": 888, "text": "swapped"}

    assert replacing_parcel.beanie_state.changes() == {
        "detail": {"count": 888, "text": "swapped"}
    }


def test_previous_changes_reflect_the_diff_between_the_two_most_recent_snapshots(
    kept_parcel,
):
    kept_parcel.detail.count = 444
    kept_parcel.detail.text = "shifted"
    kept_parcel.detail.marks.append(77)

    # not yet snapshotted, so there is no "previous" transition yet
    assert kept_parcel.beanie_state.previous_changes() == {}

    kept_parcel.beanie_state.snapshot()

    assert kept_parcel.beanie_state.previous_changes() == {
        "detail.count": 444,
        "detail.text": "shifted",
        "detail.marks": [1, 2, 3, 4, 5, 77],
    }
