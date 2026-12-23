import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLinkList, Link, LinkList, LinkStatus
from tests.support.database import init

pytestmark = pytest.mark.contract


class Bed(Document):
    slot: int = 0


class Ward(Document):
    beds: list[Link[Bed]] = Field(default_factory=list)
    overflow_beds: list[Link[Bed]] | None = None


@pytest.fixture
async def db_session():
    async with init(Bed, Ward) as database:
        yield database


async def populate_ward(total: int) -> tuple[Ward, list[Bed]]:
    beds = [await Bed(slot=i).insert() for i in range(total)]
    ward = await Ward(beds=beds).insert()
    return ward, beds


def test_public_exports_in_beanie_fields():
    assert issubclass(BackLinkList, LinkList)
    assert {member.name for member in LinkStatus} == {
        "NOT_FETCHED",
        "PARTIAL",
        "FETCHED",
    }


async def test_get_without_fetch_links_returns_unfetched_link_list(db_session):
    ward, _ = await populate_ward(2)

    loaded = await Ward.get(ward.id)

    assert loaded is not None
    assert type(loaded.beds) is LinkList
    assert loaded.beds.status is LinkStatus.NOT_FETCHED
    assert loaded.beds.fetched_count == 0


async def test_get_with_fetch_links_returns_fetched_link_list(db_session):
    ward, _ = await populate_ward(2)

    loaded = await Ward.get(ward.id, fetch_links=True)

    assert loaded is not None
    assert type(loaded.beds) is LinkList
    assert loaded.beds.status is LinkStatus.FETCHED
    assert loaded.beds.fetched_count == 2
    assert all(isinstance(item, Bed) for item in loaded.beds)


def test_fresh_instance_wraps_list_fields_in_link_list(db_session):
    ward = Ward(beds=[], overflow_beds=[])

    assert type(ward.beds) is LinkList
    assert type(ward.overflow_beds) is LinkList
    assert Ward().overflow_beds is None


async def test_fetch_link_and_fetch_all_links_preserve_link_list_and_status(
    db_session,
):
    ward, _ = await populate_ward(2)

    single = await Ward.get(ward.id)
    assert single is not None
    await single.fetch_link("beds")
    assert type(single.beds) is LinkList
    assert single.beds.status is LinkStatus.FETCHED

    all_links = await Ward.get(ward.id)
    assert all_links is not None
    await all_links.fetch_all_links()
    assert type(all_links.beds) is LinkList
    assert all_links.beds.status is LinkStatus.FETCHED


async def test_assigning_plain_python_list_coerces_to_link_list(db_session):
    bed = await Bed(slot=1).insert()
    ward = Ward()

    ward.beds = [bed]
    ward.overflow_beds = []

    assert type(ward.beds) is LinkList
    assert ward.beds.status is LinkStatus.FETCHED
    assert type(ward.overflow_beds) is LinkList


async def test_link_list_supports_standard_list_operations(db_session):
    ward, _ = await populate_ward(2)
    unfetched = await Ward.get(ward.id)
    fetched = await Ward.get(ward.id, fetch_links=True)

    assert unfetched is not None
    assert fetched is not None
    assert fetched.beds == list(fetched.beds)
    assert len(fetched.beds) == 2
    assert [bed.slot for bed in fetched.beds[::-1]] == [1, 0]
    assert unfetched.beds != fetched.beds


async def test_deleted_middle_target_produces_partial_status(db_session):
    ward, beds = await populate_ward(3)
    await beds[1].delete()

    loaded = await Ward.get(ward.id, fetch_links=True)

    assert loaded is not None
    assert len(loaded.beds) == 3
    assert loaded.beds.status is LinkStatus.PARTIAL
    assert loaded.beds.fetched_count == 2
    assert isinstance(loaded.beds[1], Link)
    assert isinstance(loaded.beds[0], Bed)


async def test_all_targets_deleted_produces_not_fetched_status(db_session):
    ward, beds = await populate_ward(2)
    for bed in beds:
        await bed.delete()

    loaded = await Ward.get(ward.id, fetch_links=True)

    assert loaded is not None
    assert len(loaded.beds) == 2
    assert loaded.beds.status is LinkStatus.NOT_FETCHED
    assert loaded.beds.fetched_count == 0


async def test_empty_beds_with_fetch_links_is_fetched_with_zero_count(
    db_session,
):
    ward = await Ward(beds=[]).insert()

    loaded = await Ward.get(ward.id, fetch_links=True)

    assert loaded is not None
    assert loaded.beds.status is LinkStatus.FETCHED
    assert loaded.beds.fetched_count == 0


async def test_dynamic_mutation_tracking_on_unfetched_link_list(db_session):
    ward, beds_list = await populate_ward(3)
    loaded = await Ward.get(ward.id)
    assert loaded is not None
    assert loaded.beds.fetched_count == 0

    loaded.beds[0] = beds_list[0]
    assert loaded.beds.fetched_count == 1
    assert loaded.beds.status is LinkStatus.PARTIAL

    loaded.beds.append(beds_list[2])
    assert loaded.beds.fetched_count == 2
    assert len(loaded.beds) == 4

    loaded.beds.pop(0)
    assert loaded.beds.fetched_count == 1

    loaded.beds[:] = beds_list
    assert loaded.beds.fetched_count == 3
    assert loaded.beds.status is LinkStatus.FETCHED

    loaded.beds.clear()
    assert loaded.beds.fetched_count == 0
    assert loaded.beds.status is LinkStatus.FETCHED


async def test_length_and_fetched_count_differ_when_last_bed_deleted(
    db_session,
):
    ward, beds = await populate_ward(3)
    await beds[2].delete()

    loaded = await Ward.get(ward.id, fetch_links=True)

    assert loaded is not None
    assert (len(loaded.beds), loaded.beds.fetched_count) == (3, 2)
    assert loaded.beds.status is LinkStatus.PARTIAL


async def test_saving_partial_ward_preserves_all_references_in_mongodb(
    db_session,
):
    ward, beds = await populate_ward(3)
    await beds[1].delete()
    loaded = await Ward.get(ward.id, fetch_links=True)
    assert loaded is not None
    assert loaded.beds.status is LinkStatus.PARTIAL

    await loaded.save()

    raw = await Ward.get_pymongo_collection().find_one({"_id": ward.id})
    assert raw is not None
    assert len(raw["beds"]) == 3


async def test_json_dump_and_deep_copy_preserve_link_list_data(db_session):
    ward, beds = await populate_ward(2)
    fetched = await Ward.get(ward.id, fetch_links=True)
    unfetched = await Ward.get(ward.id)
    assert fetched is not None
    assert unfetched is not None

    fetched_dump = fetched.model_dump(mode="json")["beds"]
    assert [item["slot"] for item in fetched_dump] == [0, 1]

    unfetched_dump = unfetched.model_dump(mode="json")["beds"]
    assert [item["$id"] for item in unfetched_dump] == [
        str(bed.id) for bed in beds
    ]

    copied = fetched.model_copy(deep=True)
    assert type(copied.beds) is LinkList
    assert copied.beds.fetched_count == 2


def test_automatic_link_list_wrapping_preserves_model_fields_set(db_session):
    assert Ward().model_fields_set == set()
    assert Ward(beds=[]).model_fields_set == {"beds"}


@pytest.mark.parametrize(
    "build_ward",
    [
        lambda: Ward(beds=[]),
        lambda: Ward.model_validate({"beds": []}),
        lambda: Ward.model_validate_json('{"beds": []}'),
        lambda: Ward(),
    ],
    ids=["init_list", "model_validate", "model_validate_json", "default"],
)
def test_construction_paths_wrap_beds_as_link_list(db_session, build_ward):
    ward = build_ward()

    assert type(ward.beds) is LinkList


async def test_passing_existing_link_list_preserves_type_and_equality(
    db_session,
):
    bed = await Bed(slot=7).insert()
    existing = LinkList([bed])

    ward = Ward(beds=existing)

    assert type(ward.beds) is LinkList
    assert ward.beds == existing


def test_optional_overflow_beds_default_none_and_empty_list_wrapped(
    db_session,
):
    assert Ward().overflow_beds is None
    assert type(Ward(overflow_beds=[]).overflow_beds) is LinkList


async def test_wrapped_link_list_survives_insert_and_reload(db_session):
    bed = await Bed(slot=3).insert()
    ward = await Ward(beds=[bed]).insert()

    loaded = await Ward.get(ward.id)

    assert loaded is not None
    assert type(loaded.beds) is LinkList
    assert [link.ref.id for link in loaded.beds] == [bed.id]
