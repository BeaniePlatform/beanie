"""Link fields accept documents, Links, DBRefs, two-key reference dicts, and
bare ids across default ObjectId, custom int/UUID/str ids, inheritance
families, and custom Link subclasses, while refusing null or malformed values
with clear errors and hints."""

import json
from copy import deepcopy
from typing import Any, TypeVar
from uuid import UUID, uuid4

import pytest
from bson import DBRef, ObjectId
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from beanie import Document
from beanie.fields import Link, PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.contract

T = TypeVar("T")


class Signal(Document):
    aspect: str = ""


class Platform(Document):
    main_signal: Link[Signal]
    aux_signal: Link[Signal] | None = None
    signals: list[Link[Signal]] = Field(default_factory=list)


class TrainCar(Document):
    class Settings:
        is_root = True


class Coach(TrainCar):
    grade: str = "standard"


class Track(Document):
    coach: Link[Coach] | None = None
    train_car: Link[TrainCar] | None = None


class Switch(Document):
    class Settings:
        is_root = True


class Relay(Switch):
    voltage: float = 1.0


class ControlBox(Document):
    relay: Link[Relay]


class Pass(Document):
    id: int
    note: str = ""


class PassHolder(Document):
    target: Link[Pass]


class Manifest(Document):
    id: UUID
    note: str = ""


class ManifestHolder(Document):
    target: Link[Manifest]


class Waypoint(Document):
    id: str
    note: str = ""


class WaypointHolder(Document):
    target: Link[Waypoint]


class Coupler(BaseModel):
    gauge: int = 0


class CouplerHolder(BaseModel):
    coupler: Link[Coupler]


class CustomLink(Link[T]):
    pass


def validate_in_mode(
    model: type[BaseModel], payload: dict[str, Any], mode: str
) -> Any:
    if mode == "python":
        return model.model_validate(payload)
    return model.model_validate_json(json.dumps(payload, default=str))


@pytest.fixture
async def station_db():
    async with init(Signal, Platform) as database:
        yield database


@pytest.fixture
async def family_db():
    async with init(
        TrainCar, Coach, Track, Switch, Relay, ControlBox
    ) as database:
        yield database


@pytest.fixture
async def custom_id_db():
    async with init(
        Pass,
        PassHolder,
        Manifest,
        ManifestHolder,
        Waypoint,
        WaypointHolder,
    ) as database:
        yield database


def test_none_is_rejected_for_required_link_and_accepted_for_optional_link(
    station_db,
):
    with pytest.raises(ValidationError):
        Platform.model_validate({"main_signal": None})

    oid = ObjectId()
    platform = Platform.model_validate(
        {"main_signal": DBRef("Signal", oid), "aux_signal": None}
    )
    assert platform.aux_signal is None


def test_none_for_required_link_exact_message_and_hint(station_db):
    with pytest.raises(ValidationError) as caught:
        Platform.model_validate({"main_signal": None})
    error = caught.value.errors()[0]
    assert error["msg"] == (
        "Value error, Nothing to link to: expected a document, a reference "
        "or an id, but the value is None."
    )
    assert error["ctx"]["error"].beanie_hint == (
        "Give a document, a reference or an id, or declare the field as "
        "Link[...] | None to allow None."
    )


def test_none_inside_list_of_links_reports_index_and_hint(station_db):
    oid = ObjectId()
    with pytest.raises(ValidationError) as caught:
        Platform.model_validate(
            {
                "main_signal": DBRef("Signal", oid),
                "signals": [DBRef("Signal", oid), None],
            }
        )
    error = caught.value.errors()[0]
    assert error["loc"] == ("signals", 1)
    assert error["msg"].startswith("Value error, Nothing to link to")
    assert error["ctx"]["error"].beanie_hint == (
        "Give a document, a reference or an id, or declare the field as "
        "Link[...] | None to allow None."
    )


def test_existing_link_preserves_object_identity(station_db):
    link = Link(DBRef("Signal", ObjectId()), Signal)
    platform = Platform.model_validate({"main_signal": link})
    assert platform.main_signal is link


def test_subclass_link_on_base_field_preserves_identity_and_document_class(
    family_db,
):
    coach_link = Link(DBRef("TrainCar", ObjectId()), Coach)
    track = Track.model_validate({"train_car": coach_link})
    assert track.train_car is coach_link
    assert track.train_car.document_class is Coach


def test_dbref_becomes_unfetched_link(station_db):
    dbref = DBRef("Signal", ObjectId())
    platform = Platform.model_validate({"main_signal": dbref})
    assert type(platform.main_signal) is Link
    assert platform.main_signal.ref == dbref
    assert platform.main_signal.document_class is Signal


def test_document_instance_preserves_identity_for_exact_and_subclass(
    station_db, family_db
):
    signal = Signal(aspect="green")
    platform = Platform.model_validate({"main_signal": signal})
    assert platform.main_signal is signal

    coach = Coach(grade="sleeper")
    track = Track.model_validate({"train_car": coach})
    assert track.train_car is coach


@pytest.mark.parametrize("mode", ["python", "json"])
def test_two_key_reference_dict_becomes_unfetched_link_with_pydantic_object_id(
    station_db, mode
):
    oid = ObjectId()
    platform = validate_in_mode(
        Platform,
        {"main_signal": {"id": oid, "collection": "Signal"}},
        mode,
    )
    assert type(platform.main_signal) is Link
    assert type(platform.main_signal.ref.id) is PydanticObjectId
    assert platform.main_signal.ref.id == oid
    assert platform.main_signal.ref.collection == "Signal"


def test_reference_dict_with_reversed_key_order_is_accepted(station_db):
    oid = ObjectId()
    platform = Platform.model_validate(
        {"main_signal": {"collection": "Signal", "id": oid}}
    )
    assert type(platform.main_signal) is Link
    assert platform.main_signal.ref == DBRef("Signal", oid)


def test_string_object_id_inside_reference_dict_converts_to_pydantic_object_id(
    station_db,
):
    oid = ObjectId()
    platform = Platform.model_validate(
        {"main_signal": {"id": str(oid), "collection": "Signal"}}
    )
    assert type(platform.main_signal) is Link
    assert type(platform.main_signal.ref.id) is PydanticObjectId
    assert platform.main_signal.ref.id == oid


@pytest.mark.parametrize("mode", ["python", "json"])
def test_null_id_in_reference_dict_fails_for_required_and_optional_links(
    station_db, mode
):
    with pytest.raises(ValidationError):
        validate_in_mode(
            Platform,
            {"main_signal": {"id": None, "collection": "Signal"}},
            mode,
        )

    oid = ObjectId()
    with pytest.raises(ValidationError):
        validate_in_mode(
            Platform,
            {
                "main_signal": {"id": oid, "collection": "Signal"},
                "aux_signal": {"id": None, "collection": "Signal"},
            },
            mode,
        )


def test_null_id_in_reference_dict_exact_message_and_hint(station_db):
    with pytest.raises(ValidationError) as caught:
        Platform.model_validate(
            {"main_signal": {"id": None, "collection": "Signal"}}
        )
    error = caught.value.errors()[0]
    assert error["msg"] == "Value error, A reference cannot have a null id."
    assert error["ctx"]["error"].beanie_hint == (
        "Give the id of the stored document in the reference."
    )


def test_null_id_in_list_of_links_reports_index_location(station_db):
    oid = ObjectId()
    with pytest.raises(ValidationError) as caught:
        Platform.model_validate(
            {
                "main_signal": {"id": oid, "collection": "Signal"},
                "signals": [{"id": None, "collection": "Signal"}],
            }
        )
    assert caught.value.errors()[0]["loc"] == ("signals", 0)


def test_other_dicts_are_validated_as_target_documents(station_db):
    oid = ObjectId()
    with_aspect = Platform.model_validate(
        {"main_signal": {"id": oid, "aspect": "amber"}}
    )
    assert isinstance(with_aspect.main_signal, Signal)
    assert with_aspect.main_signal.id == oid
    assert with_aspect.main_signal.aspect == "amber"

    empty = Platform.model_validate({"main_signal": {}})
    assert isinstance(empty.main_signal, Signal)

    single_key = Platform.model_validate(
        {"main_signal": {"collection": "Signal"}}
    )
    assert isinstance(single_key.main_signal, Signal)

    with pytest.raises(ValidationError):
        Platform.model_validate({"main_signal": {"aspect": [1, 2]}})


async def test_raw_stored_subclass_dict_with_class_id_builds_subclass_instance(
    family_db,
):
    coach = await Coach(grade="first").insert()
    raw = await TrainCar.get_pymongo_collection().find_one({"_id": coach.id})
    assert raw is not None
    assert "_class_id" in raw

    track = Track.model_validate({"train_car": raw})
    assert isinstance(track.train_car, Coach)
    assert track.train_car.grade == "first"


def test_wrong_model_or_wrong_document_is_refused(station_db):
    with pytest.raises(ValidationError):
        Platform.model_validate({"main_signal": Coupler(gauge=1435)})

    other_platform = Platform.model_validate(
        {"main_signal": DBRef("Signal", ObjectId())}
    )
    with pytest.raises(ValidationError):
        Platform.model_validate({"main_signal": other_platform})


def test_bare_id_forms_become_unfetched_link_with_pydantic_object_id(
    station_db,
):
    oid = ObjectId()
    for candidate, mode in (
        (str(oid), "python"),
        (str(oid), "json"),
        (oid, "python"),
    ):
        platform = validate_in_mode(Platform, {"main_signal": candidate}, mode)
        assert type(platform.main_signal) is Link
        assert type(platform.main_signal.ref.id) is PydanticObjectId
        assert platform.main_signal.ref.id == oid
        assert platform.main_signal.ref.collection == "Signal"


def test_bare_id_for_root_family_subclasses_uses_root_collection(family_db):
    coach_id = ObjectId()
    track = Track.model_validate({"coach": coach_id})
    assert isinstance(track.coach, Link)
    assert track.coach.ref == DBRef("TrainCar", coach_id)

    relay_id = ObjectId()
    control_box = ControlBox.model_validate({"relay": relay_id})
    assert isinstance(control_box.relay, Link)
    assert control_box.relay.ref == DBRef("Switch", relay_id)


@pytest.mark.parametrize(
    "bad_value",
    [
        "not an id",
        5,
        1.5,
        True,
        [str(ObjectId())],
        (ObjectId(),),
        {ObjectId()},
        b"nope",
    ],
)
def test_invalid_bare_values_are_refused(station_db, bad_value):
    with pytest.raises(ValidationError):
        Platform.model_validate({"main_signal": bad_value})


@pytest.mark.parametrize(
    "raw_id, expected_id",
    [("12", 12), (12, 12), ("0", 0), (0, 0)],
)
def test_int_id_target_accepts_int_and_numeric_strings(
    custom_id_db, raw_id, expected_id
):
    holder = PassHolder.model_validate({"target": raw_id})
    assert type(holder.target) is Link
    assert type(holder.target.ref.id) is int
    assert holder.target.ref.id == expected_id
    assert holder.target.ref.collection == "Pass"


@pytest.mark.parametrize("bad_value", ["abc", True, [1], (1,), {1}, 1.5])
def test_int_id_target_refuses_non_integer_values(custom_id_db, bad_value):
    with pytest.raises(ValidationError):
        PassHolder.model_validate({"target": bad_value})


def test_uuid_id_target_accepts_uuid_string_and_refuses_invalid_values(
    custom_id_db,
):
    uid = uuid4()
    holder = ManifestHolder.model_validate({"target": str(uid)})
    assert type(holder.target) is Link
    assert holder.target.ref.id == uid
    assert holder.target.ref.collection == "Manifest"

    for bad_value in ("nope", 5, True):
        with pytest.raises(ValidationError):
            ManifestHolder.model_validate({"target": bad_value})


def test_plain_base_model_target_without_id_defaults_to_pydantic_object_id():
    oid = ObjectId()
    holder = CouplerHolder.model_validate(
        {"coupler": {"id": str(oid), "collection": "Coupler"}}
    )
    assert type(holder.coupler) is Link
    assert type(holder.coupler.ref.id) is PydanticObjectId
    assert holder.coupler.ref.id == oid

    with pytest.raises(ValidationError):
        CouplerHolder.model_validate(
            {"coupler": {"id": "nope", "collection": "Coupler"}}
        )


def test_str_id_target_accepts_string_and_refuses_non_string_values(
    custom_id_db,
):
    holder = WaypointHolder.model_validate({"target": "abc"})
    assert type(holder.target) is Link
    assert holder.target.ref.id == "abc"
    assert holder.target.ref.collection == "Waypoint"

    for bad_value in (5, True, [1]):
        with pytest.raises(ValidationError):
            WaypointHolder.model_validate({"target": bad_value})


def test_custom_generic_link_subclass_preserves_custom_type(station_db):
    oid = ObjectId()
    result = TypeAdapter(CustomLink[Signal]).validate_python(
        DBRef("Signal", oid)
    )
    assert type(result) is CustomLink
    assert result.ref == DBRef("Signal", oid)


def test_mixed_list_of_link_forms_converts_each_item_independently(station_db):
    signal = Signal(aspect="yellow")
    dict_id = ObjectId()
    dbref_id = ObjectId()
    bare_id = ObjectId()

    platform = Platform.model_validate(
        {
            "main_signal": DBRef("Signal", ObjectId()),
            "signals": [
                signal,
                {"id": dict_id, "collection": "Signal"},
                DBRef("Signal", dbref_id),
                str(bare_id),
            ],
        }
    )
    assert platform.signals[0] is signal
    assert type(platform.signals[1]) is Link
    assert platform.signals[1].ref == DBRef("Signal", dict_id)
    assert type(platform.signals[2]) is Link
    assert platform.signals[2].ref == DBRef("Signal", dbref_id)
    assert type(platform.signals[3]) is Link
    assert platform.signals[3].ref == DBRef("Signal", bare_id)


def test_model_validate_does_not_mutate_input_dict(station_db):
    oid = ObjectId()
    payload = {
        "main_signal": {"id": oid, "collection": "Signal"},
        "signals": [{"id": ObjectId(), "collection": "Signal"}],
    }
    snapshot = deepcopy(payload)
    Platform.model_validate(payload)
    assert payload == snapshot


def test_model_validate_json_null_int_and_invalid_forms(
    station_db, custom_id_db
):
    with pytest.raises(ValidationError):
        Platform.model_validate_json('{"main_signal": null}')

    oid = ObjectId()
    platform = Platform.model_validate_json(
        json.dumps(
            {
                "main_signal": {"id": str(oid), "collection": "Signal"},
                "aux_signal": None,
            }
        )
    )
    assert platform.aux_signal is None

    pass_holder = PassHolder.model_validate_json('{"target": 7}')
    assert type(pass_holder.target) is Link
    assert pass_holder.target.ref.id == 7

    with pytest.raises(ValidationError):
        Platform.model_validate_json('{"main_signal": 7}')

    with pytest.raises(ValidationError):
        Platform.model_validate_json('{"main_signal": ["a"]}')
