"""Reference validation checks the target collection name across dict, DBRef,
Link, root-inheritance families, uninitialized targets, forward references,
and stored database rows."""

import json
from typing import Any

import pytest
from bson import DBRef, ObjectId
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from beanie import Document
from beanie.exceptions import CollectionNotInitializedError, StoredDataError
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.contract


class Buoy(Document):
    depth: int = 0


class Pier(Document):
    primary_buoy: Link[Buoy]
    backup_buoy: Link[Buoy] | None = None
    channel_buoys: list[Link[Buoy]] = Field(default_factory=list)


class Vessel(Document):
    class Settings:
        is_root = True


class Tugboat(Vessel):
    pass


class Berth(Document):
    tugboat: Link[Tugboat] | None = None
    vessel: Link[Vessel] | None = None


class Beacon(Document):
    class Settings:
        is_root = True


class Foghorn(Beacon):
    decibels: float = 1.0


class Harbor(Document):
    signal: Link[Foghorn]


class Ledger(Document):
    seq: int = 0


class LedgerEntry(BaseModel):
    entry: Link[Ledger]


class DelayedBuoyRef(BaseModel):
    buoy: Link["Buoy"]


def validate_in_mode(
    model: type[BaseModel], payload: dict[str, Any], mode: str
) -> Any:
    if mode == "python":
        return model.model_validate(payload)
    return model.model_validate_json(json.dumps(payload, default=str))


@pytest.fixture
async def pier_db():
    async with init(Buoy, Pier) as database:
        yield database


@pytest.fixture
async def buoy_only_db():
    async with init(Buoy) as database:
        yield database


@pytest.fixture
async def family_db():
    async with init(Vessel, Tugboat, Berth) as database:
        yield database


@pytest.fixture
async def second_family_db():
    async with init(Beacon, Foghorn, Harbor) as database:
        yield database


@pytest.fixture
async def both_families_db():
    async with init(
        Vessel, Tugboat, Berth, Beacon, Foghorn, Harbor
    ) as database:
        yield database


@pytest.mark.parametrize("mode", ["python", "json"])
@pytest.mark.parametrize("bad_collection", [5, None, ["Buoy"], 1.5, True])
def test_non_text_collection_in_reference_is_refused(
    pier_db, mode, bad_collection
):
    payload = {
        "primary_buoy": {"id": ObjectId(), "collection": bad_collection}
    }
    with pytest.raises(ValidationError) as caught:
        validate_in_mode(Pier, payload, mode)
    error = caught.value.errors()[0]
    assert error["loc"] == ("primary_buoy",)
    assert "text" in error["msg"]


def test_bytes_collection_in_reference_is_refused(pier_db):
    payload = {"primary_buoy": {"id": ObjectId(), "collection": b"Buoy"}}
    with pytest.raises(ValidationError) as caught:
        Pier.model_validate(payload)
    error = caught.value.errors()[0]
    assert error["loc"] == ("primary_buoy",)
    assert "text" in error["msg"]
    assert "bytes" in error["msg"]


@pytest.mark.parametrize(
    "bad_collection, expected_msg",
    [
        (
            5,
            "Value error, In a reference the collection has to be text; "
            "5 is a int.",
        ),
        (
            b"Buoy",
            "Value error, In a reference the collection has to be text; "
            "b'Buoy' is a bytes.",
        ),
    ],
)
def test_non_text_collection_exact_error_message(
    pier_db, bad_collection, expected_msg
):
    payload = {
        "primary_buoy": {"id": ObjectId(), "collection": bad_collection}
    }
    with pytest.raises(ValidationError) as caught:
        Pier.model_validate(payload)
    assert caught.value.errors()[0]["msg"] == expected_msg


def test_non_text_collection_reports_nested_list_and_optional_locations(
    pier_db,
):
    oid = ObjectId()
    with pytest.raises(ValidationError) as list_caught:
        Pier.model_validate(
            {
                "primary_buoy": {"id": oid, "collection": "Buoy"},
                "channel_buoys": [
                    {"id": oid, "collection": "Buoy"},
                    {"id": oid, "collection": 7},
                ],
            }
        )
    assert list_caught.value.errors()[0]["loc"] == ("channel_buoys", 1)

    with pytest.raises(ValidationError) as opt_caught:
        Pier.model_validate(
            {
                "primary_buoy": {"id": oid, "collection": "Buoy"},
                "backup_buoy": {"id": oid, "collection": 7},
            }
        )
    assert opt_caught.value.errors()[0]["loc"] == ("backup_buoy",)


@pytest.mark.parametrize("mode", ["python", "json"])
def test_empty_collection_is_refused_for_initialized_and_uninitialized_targets(
    pier_db, mode
):
    oid = ObjectId()
    expected = "Value error, In a reference the collection cannot be empty."

    with pytest.raises(ValidationError) as pier_caught:
        validate_in_mode(
            Pier, {"primary_buoy": {"id": oid, "collection": ""}}, mode
        )
    assert pier_caught.value.errors()[0]["msg"] == expected

    with pytest.raises(ValidationError) as ledger_caught:
        validate_in_mode(
            LedgerEntry, {"entry": {"id": oid, "collection": ""}}, mode
        )
    assert ledger_caught.value.errors()[0]["msg"] == expected


@pytest.mark.parametrize("mode", ["python", "json"])
def test_own_collection_name_is_accepted(pier_db, mode):
    oid = ObjectId()
    pier = validate_in_mode(
        Pier, {"primary_buoy": {"id": oid, "collection": "Buoy"}}, mode
    )
    assert isinstance(pier.primary_buoy, Link)
    assert pier.primary_buoy.ref.collection == "Buoy"
    assert pier.primary_buoy.ref.id == oid


def test_reference_dict_with_reversed_key_order_is_accepted(pier_db):
    oid = ObjectId()
    pier = Pier.model_validate(
        {"primary_buoy": {"collection": "Buoy", "id": oid}}
    )
    assert isinstance(pier.primary_buoy, Link)
    assert pier.primary_buoy.ref.collection == "Buoy"
    assert pier.primary_buoy.ref.id == oid


@pytest.mark.parametrize("mode", ["python", "json"])
@pytest.mark.parametrize("wrong_name", ["Pier", "nothing_like_it", "Other"])
def test_wrong_collection_name_is_refused_and_names_both_collections(
    pier_db, mode, wrong_name
):
    payload = {"primary_buoy": {"id": ObjectId(), "collection": wrong_name}}
    with pytest.raises(ValidationError) as caught:
        validate_in_mode(Pier, payload, mode)
    msg = caught.value.errors()[0]["msg"]
    assert wrong_name in msg
    assert "Buoy" in msg


def test_wrong_collection_exact_message_and_hint(pier_db):
    oid = ObjectId()
    with pytest.raises(ValidationError) as caught:
        Pier.model_validate(
            {"primary_buoy": {"id": oid, "collection": "Marinas"}}
        )
    error = caught.value.errors()[0]
    assert error["msg"] == (
        f"Value error, Reference {oid} points into collection 'Marinas', "
        "but Buoy keeps its documents in 'Buoy'."
    )
    assert error["ctx"]["error"].beanie_hint == (
        "Use a reference to the collection 'Buoy', or point the field at "
        "the class that is stored in 'Marinas'."
    )


def test_wrong_collection_in_list_reports_index_location(pier_db):
    oid = ObjectId()
    with pytest.raises(ValidationError) as caught:
        Pier.model_validate(
            {
                "primary_buoy": {"id": oid, "collection": "Buoy"},
                "channel_buoys": [{"id": oid, "collection": "Other"}],
            }
        )
    assert caught.value.errors()[0]["loc"] == ("channel_buoys", 0)


@pytest.mark.parametrize("mode", ["python", "json"])
def test_root_family_accepts_root_collection_for_base_and_subclass_links(
    family_db, mode
):
    oid = ObjectId()
    berth = validate_in_mode(
        Berth,
        {
            "tugboat": {"id": oid, "collection": "Vessel"},
            "vessel": {"id": oid, "collection": "Vessel"},
        },
        mode,
    )
    assert isinstance(berth.tugboat, Link)
    assert berth.tugboat.ref.collection == "Vessel"
    assert isinstance(berth.vessel, Link)
    assert berth.vessel.ref.collection == "Vessel"


@pytest.mark.parametrize("field_name", ["tugboat", "vessel"])
@pytest.mark.parametrize("wrong_name", ["Tugboat", "Vessels", "Buoy"])
def test_root_family_refuses_non_root_collections_on_both_fields(
    family_db, field_name, wrong_name
):
    with pytest.raises(ValidationError) as caught:
        Berth.model_validate(
            {field_name: {"id": ObjectId(), "collection": wrong_name}}
        )
    assert "Vessel" in caught.value.errors()[0]["msg"]


@pytest.mark.parametrize("wrong_name", ["Tugboat", "Vessels", "Buoy"])
def test_root_family_subclass_link_refuses_wrong_collection_as_dict_and_dbref(
    family_db, wrong_name
):
    oid = ObjectId()
    with pytest.raises(ValidationError) as dict_caught:
        Berth.model_validate(
            {"tugboat": {"id": oid, "collection": wrong_name}}
        )
    assert "Vessel" in dict_caught.value.errors()[0]["msg"]

    with pytest.raises(ValidationError) as dbref_caught:
        Berth.model_validate({"tugboat": DBRef(wrong_name, oid)})
    assert "Vessel" in dbref_caught.value.errors()[0]["msg"]


@pytest.mark.parametrize("mode", ["python", "json"])
def test_second_root_family_accepts_its_root_collection(
    second_family_db, mode
):
    oid = ObjectId()
    harbor = validate_in_mode(
        Harbor, {"signal": {"id": oid, "collection": "Beacon"}}, mode
    )
    assert isinstance(harbor.signal, Link)
    assert harbor.signal.ref.collection == "Beacon"


def test_second_root_family_accepts_dbref_to_root_collection(second_family_db):
    oid = ObjectId()
    harbor = Harbor.model_validate({"signal": DBRef("Beacon", oid)})
    assert isinstance(harbor.signal, Link)
    assert harbor.signal.ref == DBRef("Beacon", oid)


@pytest.mark.parametrize("wrong_name", ["Foghorn", "Buoy"])
def test_second_root_family_refuses_wrong_collections(
    second_family_db, wrong_name
):
    with pytest.raises(ValidationError) as caught:
        Harbor.model_validate(
            {"signal": {"id": ObjectId(), "collection": wrong_name}}
        )
    assert "Beacon" in caught.value.errors()[0]["msg"]


@pytest.mark.parametrize("mode", ["python", "json"])
def test_uninitialized_target_accepts_any_non_empty_text_collection(mode):
    oid = ObjectId()
    record = validate_in_mode(
        LedgerEntry,
        {"entry": {"id": oid, "collection": "anything_at_all"}},
        mode,
    )
    assert isinstance(record.entry, Link)
    assert record.entry.ref.collection == "anything_at_all"
    assert record.entry.ref.id == oid


def test_uninitialized_target_skips_collection_check_for_dbref_and_preserves_link():
    oid = ObjectId()
    dbref = DBRef("anything", oid)
    from_dbref = LedgerEntry.model_validate({"entry": dbref})
    assert isinstance(from_dbref.entry, Link)
    assert from_dbref.entry.ref == dbref

    existing_link = Link(dbref, Ledger)
    from_link = LedgerEntry.model_validate({"entry": existing_link})
    assert from_link.entry is existing_link


@pytest.mark.parametrize(
    "bad_value",
    [
        "not an object id",
        {"id": "not an object id", "collection": "x"},
    ],
)
def test_uninitialized_target_still_validates_id_format(bad_value):
    with pytest.raises(ValidationError):
        LedgerEntry.model_validate({"entry": bad_value})


def test_uninitialized_target_bare_object_id_defers_error_until_ref_access():
    oid = ObjectId()
    record = LedgerEntry.model_validate({"entry": oid})
    assert isinstance(record.entry, Link)
    with pytest.raises(CollectionNotInitializedError):
        _ = record.entry.ref


def test_uninitialized_target_non_reference_dict_raises_not_initialized():
    with pytest.raises(CollectionNotInitializedError):
        LedgerEntry.model_validate({"entry": {"seq": 1}})


def test_initialized_target_refuses_bad_bare_id(pier_db):
    with pytest.raises(ValidationError):
        Pier.model_validate({"primary_buoy": "not an object id"})


@pytest.mark.parametrize("mode", ["python", "json"])
def test_forward_ref_link_validates_collection_once_target_is_initialized(
    buoy_only_db, mode
):
    oid = ObjectId()
    holder = validate_in_mode(
        DelayedBuoyRef, {"buoy": {"id": oid, "collection": "Buoy"}}, mode
    )
    assert isinstance(holder.buoy, Link)
    assert holder.buoy.document_class is Buoy

    with pytest.raises(ValidationError):
        validate_in_mode(
            DelayedBuoyRef, {"buoy": {"id": oid, "collection": "Pier"}}, mode
        )


def test_unresolved_forward_ref_raises_validation_error_naming_missing_class():
    with pytest.raises(ValidationError) as link_caught:
        TypeAdapter(Link["NobodyRegistered"]).validate_python(
            DBRef("x", ObjectId())
        )
    link_text = str(link_caught.value)
    assert "NobodyRegistered" in link_text
    assert "registered" in link_text

    with pytest.raises(ValidationError) as backlink_caught:
        TypeAdapter(BackLink["NobodyRegistered"]).validate_python({})
    backlink_text = str(backlink_caught.value)
    assert "NobodyRegistered" in backlink_text
    assert "registered" in backlink_text


def test_dbref_and_link_validation_on_valid_and_wrong_collection(pier_db):
    oid = ObjectId()
    valid_ref = DBRef("Buoy", oid)
    pier = Pier.model_validate({"primary_buoy": valid_ref})
    assert isinstance(pier.primary_buoy, Link)
    assert pier.primary_buoy.ref == valid_ref

    revalidated = Pier.model_validate({"primary_buoy": pier.primary_buoy})
    assert revalidated.primary_buoy is pier.primary_buoy

    wrong_ref = DBRef("renamed_collection", oid)
    with pytest.raises(ValidationError) as dbref_caught:
        Pier.model_validate({"primary_buoy": wrong_ref})
    assert dbref_caught.value.errors()[0]["loc"] == ("primary_buoy",)

    with pytest.raises(ValidationError) as link_caught:
        Pier.model_validate({"primary_buoy": Link(wrong_ref, Buoy)})
    assert link_caught.value.errors()[0]["loc"] == ("primary_buoy",)

    with pytest.raises(ValidationError) as list_caught:
        Pier.model_validate(
            {
                "primary_buoy": valid_ref,
                "channel_buoys": [wrong_ref],
            }
        )
    assert list_caught.value.errors()[0]["loc"] == ("channel_buoys", 0)


def test_dict_with_extra_keys_is_parsed_as_document_not_reference(pier_db):
    oid = ObjectId()
    pier = Pier.model_validate({"primary_buoy": {"id": oid, "depth": 4}})
    assert isinstance(pier.primary_buoy, Buoy)
    assert pier.primary_buoy.depth == 4


@pytest.mark.parametrize("form", ["dict", "dbref", "link"])
def test_all_three_reference_forms_report_full_context_on_wrong_collection(
    pier_db, form
):
    oid = ObjectId()
    if form == "dict":
        value: Any = {"id": oid, "collection": "renamed_collection"}
    elif form == "dbref":
        value = DBRef("renamed_collection", oid)
    else:
        value = Link(DBRef("renamed_collection", oid), Buoy)

    with pytest.raises(ValidationError) as caught:
        Pier.model_validate({"primary_buoy": value})
    text = str(caught.value)
    for token in (
        "Pier",
        "primary_buoy",
        "renamed_collection",
        "Buoy",
        str(oid),
    ):
        assert token in text


def test_combined_root_families_enforce_each_family_root_collection(
    both_families_db,
):
    oid = ObjectId()
    with pytest.raises(ValidationError):
        Berth.model_validate({"tugboat": DBRef("Tugboat", oid)})

    berth = Berth.model_validate({"tugboat": DBRef("Vessel", oid)})
    assert isinstance(berth.tugboat, Link)
    assert berth.tugboat.ref == DBRef("Vessel", oid)

    with pytest.raises(ValidationError):
        Harbor.model_validate({"signal": DBRef("Foghorn", oid)})


async def test_stored_row_with_wrong_collection_raises_stored_data_error_until_repaired(
    pier_db,
):
    buoy = await Buoy(depth=12).insert()
    pier = await Pier(primary_buoy=buoy).insert()

    raw_collection = Pier.get_pymongo_collection()
    await raw_collection.update_one(
        {"_id": pier.id},
        {"$set": {"primary_buoy": DBRef("renamed_collection", buoy.id)}},
    )

    with pytest.raises(StoredDataError) as get_caught:
        await Pier.get(pier.id)
    assert "renamed_collection" in str(get_caught.value.__cause__)

    with pytest.raises(StoredDataError) as find_one_caught:
        await Pier.find_one(Pier.id == pier.id)
    assert "renamed_collection" in str(find_one_caught.value.__cause__)

    with pytest.raises(StoredDataError) as find_caught:
        await Pier.find(Pier.id == pier.id).to_list()
    assert "renamed_collection" in str(find_caught.value.__cause__)

    await raw_collection.update_one(
        {"_id": pier.id},
        {"$set": {"primary_buoy": DBRef("Buoy", buoy.id)}},
    )
    loaded = await Pier.get(pier.id)
    assert loaded is not None
    assert loaded.primary_buoy.ref == DBRef("Buoy", buoy.id)


async def test_aggregation_pipeline_setfield_repairs_stored_wrong_collection_ref(
    pier_db,
):
    buoy = await Buoy(depth=9).insert()
    pier = await Pier(primary_buoy=buoy).insert()

    raw_collection = Pier.get_pymongo_collection()
    await raw_collection.update_one(
        {"_id": pier.id},
        {"$set": {"primary_buoy": DBRef("renamed_collection", buoy.id)}},
    )

    await raw_collection.update_many(
        {"_id": pier.id},
        [
            {
                "$set": {
                    "primary_buoy": {
                        "$setField": {
                            "input": "$primary_buoy",
                            "field": {"$literal": "$ref"},
                            "value": "Buoy",
                        }
                    }
                }
            }
        ],
    )

    loaded = await Pier.get(pier.id)
    assert loaded is not None
    assert loaded.primary_buoy.ref == DBRef("Buoy", buoy.id)
