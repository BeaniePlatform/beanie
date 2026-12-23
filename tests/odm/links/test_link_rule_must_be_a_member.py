"""`link_rule` is compared with `is` in the write paths, so a string such as
"write" would do nothing and raise nothing. Every method that takes a
`link_rule` refuses a value that is not a member of its enum, with a Beanie
error and a hint, before anything is written."""

import pytest

from beanie import Document
from beanie.exceptions import UsageError
from beanie.fields import DeleteRules, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract


class Owner(Document):
    name: str = ""

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Owner) as database:
        yield database


BAD = ["write", "WRITE", 1, True]


@pytest.mark.parametrize("bad", BAD)
async def test_save_insert_replace_refuse_a_value_that_is_not_the_enum(
    database, bad
):
    doc = await Owner(name="a").insert()
    for call in (
        lambda: Owner(name="b").insert(link_rule=bad),
        lambda: Owner(name="b").save(link_rule=bad),
        lambda: doc.replace(link_rule=bad),
        lambda: doc.save(link_rule=bad),
        lambda: Owner.insert_one(Owner(name="c"), link_rule=bad),
        lambda: Owner.insert_many([Owner(name="d")], link_rule=bad),
        lambda: Owner.replace_many([doc], link_rule=bad),
    ):
        with pytest.raises(UsageError) as caught:
            await call()
        assert "link_rule" in str(caught.value)
        assert "WriteRules" in (caught.value.beanie_hint or "")
        assert (
            str(caught.value)
            == f"link_rule must be a member of WriteRules, got {bad!r}"
        )
        assert caught.value.beanie_hint == (
            "Pass one of WriteRules.DO_NOTHING, WriteRules.WRITE, "
            "not a text or a number."
        )
    assert await Owner.count() == 1


@pytest.mark.parametrize("bad", ["DELETE_LINKS", "delete", 1])
async def test_delete_refuses_a_value_that_is_not_the_enum(database, bad):
    doc = await Owner(name="a").insert()
    with pytest.raises(UsageError) as caught:
        await doc.delete(link_rule=bad)
    assert "DeleteRules" in (caught.value.beanie_hint or "")
    assert (
        str(caught.value)
        == f"link_rule must be a member of DeleteRules, got {bad!r}"
    )
    assert caught.value.beanie_hint == (
        "Pass one of DeleteRules.DO_NOTHING, DeleteRules.DELETE_LINKS, "
        "not a text or a number."
    )
    assert not doc.is_deleted()


@pytest.mark.parametrize("bad", ["RESTORE_LINKS", "restore"])
async def test_restore_refuses_a_value_that_is_not_the_enum(database, bad):
    doc = await Owner(name="a").insert()
    await doc.delete()
    with pytest.raises(UsageError) as caught:
        await doc.restore(link_rule=bad)
    assert "RestoreRules" in (caught.value.beanie_hint or "")
    assert (
        str(caught.value)
        == f"link_rule must be a member of RestoreRules, got {bad!r}"
    )
    assert caught.value.beanie_hint == (
        "Pass one of RestoreRules.RESTORE_LINKS, RestoreRules.DO_NOTHING, "
        "not a text or a number."
    )


async def test_the_members_are_still_accepted(database):
    doc = await Owner(name="a").insert(link_rule=WriteRules.WRITE)
    await doc.save(link_rule=WriteRules.DO_NOTHING)
    await doc.delete(link_rule=DeleteRules.DO_NOTHING)
    assert doc.is_deleted()
