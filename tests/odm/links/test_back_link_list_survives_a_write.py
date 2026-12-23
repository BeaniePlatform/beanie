"""A loaded list of back links stays loaded after `save()`, `replace()` and
`save_changes()`, and `save()` never writes the list."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Patient(Document):
    label: str
    clinics: list[Link["Clinic"]] = Field(default_factory=list)


class Clinic(Document):
    title: str
    members: list[BackLink[Patient]] = Field(
        json_schema_extra={"original_field": "clinics"}
    )


class Visitor(Document):
    label: str
    homes: list[Link["Hospice"]] = Field(default_factory=list)


class Hospice(Document):
    title: str
    members: list[BackLink[Visitor]] = Field(
        default_factory=list, json_schema_extra={"original_field": "homes"}
    )


class Resident(Document):
    label: str
    wards: list[Link["Infirmary"]] = Field(default_factory=list)


class Infirmary(Document):
    title: str
    members: list[BackLink[Resident]] = Field(
        json_schema_extra={"original_field": "wards"}
    )

    class Settings:
        use_state_management = True


async def test_save_keeps_a_loaded_required_list_of_back_links():
    async with init(Patient, Clinic):
        clinic = Clinic(members=[], title="north")
        await clinic.insert()
        patient = Patient(label="w1", clinics=[clinic])
        await patient.insert(link_rule=WriteRules.DO_NOTHING)
        loaded = await Clinic.get(clinic.id, fetch_links=True)
        assert [w.id for w in loaded.members] == [patient.id]

        loaded.title = "south"
        await loaded.save()

        assert [w.id for w in loaded.members] == [patient.id]
        assert all(isinstance(w, Patient) for w in loaded.members)
        again = await Clinic.get(clinic.id, fetch_links=True)
        assert again.title == "south"
        assert [w.id for w in again.members] == [patient.id]


async def test_save_keeps_a_loaded_default_list_of_back_links():
    async with init(Visitor, Hospice):
        hospice = Hospice(title="a")
        await hospice.insert()
        visitor = Visitor(label="w", homes=[hospice])
        await visitor.insert()
        loaded = await Hospice.get(hospice.id, fetch_links=True)
        assert [w.id for w in loaded.members] == [visitor.id]

        loaded.title = "b"
        await loaded.save()

        assert [w.id for w in loaded.members] == [visitor.id]


async def test_replace_keeps_a_loaded_list_of_back_links():
    async with init(Patient, Clinic):
        clinic = Clinic(members=[], title="north")
        await clinic.insert()
        patient = Patient(label="w1", clinics=[clinic])
        await patient.insert()
        loaded = await Clinic.get(clinic.id, fetch_links=True)

        await loaded.replace()

        assert [w.id for w in loaded.members] == [patient.id]


async def test_save_changes_keeps_a_loaded_list_of_back_links():
    async with init(Resident, Infirmary):
        infirmary = Infirmary(members=[], title="north")
        await infirmary.insert()
        resident = Resident(label="w1", wards=[infirmary])
        await resident.insert()
        loaded = await Infirmary.get(infirmary.id, fetch_links=True)
        loaded.title = "south"

        await loaded.save_changes()

        assert [w.id for w in loaded.members] == [resident.id]
        stored = await Infirmary.get(infirmary.id)
        assert stored.title == "south"


async def test_a_back_link_list_is_not_written_by_save():
    async with init(Patient, Clinic):
        clinic = Clinic(members=[], title="north")
        await clinic.insert()
        patient = Patient(label="w1", clinics=[clinic])
        await patient.insert()
        loaded = await Clinic.get(clinic.id, fetch_links=True)
        await loaded.save()

        row = await Clinic.get_pymongo_collection().find_one(
            {"_id": clinic.id}
        )
        assert "members" not in row
