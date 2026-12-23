"""The settings of state management are read per class: a class with the
flag on tracks its state, a class without it does not."""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.unit


class Tracked(Document):
    name: str

    class Settings:
        use_state_management = True


class Untracked(Document):
    name: str


@pytest.fixture
async def database():
    async with init(Tracked, Untracked) as database:
        yield database


def test_reflects_the_settings_toggle_per_class(database):
    assert Tracked.beanie_model.use_state_management is True
    assert Untracked.beanie_model.use_state_management is False
