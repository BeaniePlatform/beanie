"""A hard delete is governed by the Delete right and the server flag `allow_hard_delete`: no right of its own."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import PolicyError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Parcel(Document):
    label: str

    class Settings:
        name = "hard_rule_parcels"
        use_soft_delete = True


def _policy(*, allow_hard: bool) -> Policy:
    return Policy(
        mode=Mode.FULL,
        allow_hard_delete=allow_hard,
        person=effective(
            [
                AccessRole(
                    name="deleter",
                    mode=Mode.FULL,
                    collections=Collections.SELECTED,
                    select=(Name("hard_rule_parcels"),),
                    rights={Right.READ, Right.DELETE},
                )
            ]
        ),
    )


@pytest.fixture
async def shelf() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("hard_rule") as db:
        await init_on(db, Parcel)
        await Parcel(label="a").insert()
        yield db


async def test_delete_right_with_the_server_flag_removes_for_good(
    shelf: AsyncDatabase[Any],
) -> None:
    service = DataService(
        shelf,
        _policy(allow_hard=True),
        models={"hard_rule_parcels": Parcel},
    )
    result = await service.delete(
        "hard_rule_parcels", {"label": "a"}, hard=True
    )
    assert result.affected == 1
    assert await shelf["hard_rule_parcels"].count_documents({}) == 0


async def test_without_the_server_flag_a_hard_delete_is_refused(
    shelf: AsyncDatabase[Any],
) -> None:
    service = DataService(
        shelf,
        _policy(allow_hard=False),
        models={"hard_rule_parcels": Parcel},
    )
    with pytest.raises(PolicyError, match="allow_hard_delete") as caught:
        await service.delete("hard_rule_parcels", {"label": "a"}, hard=True)
    assert caught.value.beanie_hint
    assert await shelf["hard_rule_parcels"].count_documents({}) == 1


def test_the_rights_have_no_delete_permanently_and_no_write_pipeline() -> None:
    stored = {right.value for right in Right}
    assert "hard_delete" not in stored
    assert "write_stages" not in stored
    assert Mode.FULL.rights == Mode.NO_DELETE.rights | {Right.DELETE}
