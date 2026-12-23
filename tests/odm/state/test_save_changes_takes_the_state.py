"""`save_changes()` and `save()` write what changed and take the new values
as the saved state (the previous one when `save_previous` is on); a private
attribute of a nested model is not lost; a linked document found with
`fetch_links` saves its own changes."""

import pytest
from pydantic import BaseModel, PrivateAttr

from beanie import Document
from beanie.fields import Link, WriteRules
from tests.support.database import init


class ParcelDetail(BaseModel):
    _secret: str = PrivateAttr(default="PRIVATE")
    count: int = 100
    text: str = "test"

    def change_secret(self):
        self._secret = "PRIVATE_CHANGED"

    def get_secret(self):
        return self._secret


class Parcel(Document):
    weight: int
    volume: int
    detail: ParcelDetail

    class Settings:
        use_state_management = True


class KeptParcel(Document):
    weight: int
    volume: int
    detail: ParcelDetail

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class Lock(Document):
    position: int

    class Settings:
        use_revision = True
        use_state_management = True


class Window(Document):
    width: int
    height: int
    lock: Link[Lock]

    class Settings:
        use_revision = True
        use_state_management = True


class House(Document):
    windows: list[Link[Window]]

    class Settings:
        use_revision = True
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Parcel, KeptParcel, Lock, Window, House) as database:
        yield database


pytestmark = pytest.mark.feature


async def test_save_changes_refreshes_saved_state_and_persists(database):
    parcel = await Parcel(weight=5, volume=9, detail=ParcelDetail()).insert()
    assert parcel.beanie_state.saved_state["weight"] == 5
    assert parcel.beanie_state.previous_saved_state is None

    parcel.weight = 246
    parcel.detail.change_secret()
    assert parcel.detail.get_secret() == "PRIVATE_CHANGED"

    await parcel.save_changes()

    assert parcel.beanie_state.saved_state["weight"] == 246
    assert parcel.beanie_state.previous_saved_state is None
    assert parcel.detail.get_secret() == "PRIVATE_CHANGED"

    reloaded = await Parcel.get(parcel.id)
    assert reloaded.weight == 246


async def test_save_changes_with_previous_tracking_keeps_the_prior_snapshot(
    database,
):
    parcel = await KeptParcel(
        weight=5, volume=9, detail=ParcelDetail()
    ).insert()
    assert parcel.beanie_state.saved_state["weight"] == 5
    # nothing was saved before the insert, so there is no previous state yet
    assert parcel.beanie_state.previous_saved_state is None

    parcel.weight = 531
    parcel.detail.change_secret()
    assert parcel.detail.get_secret() == "PRIVATE_CHANGED"

    await parcel.save_changes()

    assert parcel.beanie_state.saved_state["weight"] == 531
    assert parcel.beanie_state.previous_saved_state["weight"] == 5
    assert parcel.detail.get_secret() == "PRIVATE_CHANGED"

    reloaded = await KeptParcel.get(parcel.id)
    assert reloaded.weight == 531


async def test_a_linked_document_reached_via_fetch_links_can_save_changes_on_its_own(
    database,
):
    windows = [
        Window(width=30, height=45, lock=Lock(position=12)),
        Window(width=33, height=48, lock=Lock(position=17)),
    ]
    await House(windows=windows).insert(link_rule=WriteRules.WRITE)

    houses = await House.all(fetch_links=True).to_list()
    window = houses[0].windows[0]
    window.width = 555
    window.lock.position = 666
    await window.save_changes()
