"""A table of what the five places that put a stored row on an object carry
over: `refresh()`, `update()`, `state.rollback()`, `validate_self()` and
`fetch_all_links()`. `refresh()`, `update()` and `rollback()` keep a loaded
back list and a fetched link that the stored side still points to.

Scenario for every place: a document loaded with `fetch_links=True` (a
fetched `tag`, a loaded back list `members`), local edits `title="local"` and
`secret="local-secret"` (an excluded field), then the stored row is changed
outside (`title="out"`, the frozen `fixed="g"`, `tag` -> another tag) and the
place runs."""

from typing import Annotated
from uuid import uuid4

import pytest
from bson import Binary
from pydantic import AfterValidator, Field

from beanie import Document
from beanie.fields import BackLink, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Member(Document):
    name: str = ""
    owner: Link["Owner"] | None = None


class Tag(Document):
    name: str = ""


class Owner(Document):
    title: str = ""
    secret: str = Field(default="", exclude=True)
    fixed: str = Field(default="f", frozen=True)
    nick: Annotated[str, AfterValidator(str.strip)] = ""
    tag: Link[Tag] | None = None
    members: list[BackLink[Member]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )

    class Settings:
        use_revision = True
        use_state_management = True
        validate_on_save = True


@pytest.fixture
async def database():
    async with init(Member, Tag, Owner) as database:
        yield database


async def run_place(place: str, same_tag: bool = False) -> dict:
    t1 = await Tag(name="t1").insert()
    t2 = await Tag(name="t2").insert()
    owner = await Owner(title="o", secret="s", tag=t1).insert(
        link_rule=WriteRules.WRITE
    )
    await Member(name="m", owner=owner).insert()
    # fetch_all_links() reads nothing when every link is fetched already, so
    # for that place the document is loaded with its links unfetched
    local = await Owner.get(owner.id, fetch_links=place != "fetch_all_links")
    assert isinstance(local, Owner)
    revision_before = local.beanie_revision_id
    if place != "update":
        # update() refuses a document with unsaved changes
        local.title = "local"
        local.secret = "local-secret"
        local.nick = "  x  "
    await Owner.get_pymongo_collection().update_one(
        {"_id": owner.id},
        {
            "$set": {
                "title": "out",
                "fixed": "g",
                "tag": (t1 if same_tag else t2).to_ref(),
                # the revision moves outside too, so that a place that does
                # not copy it shows (update() would refuse: it checks it)
                **(
                    {}
                    if place == "update"
                    else {
                        str(Owner.beanie_state.revision_id): Binary.from_uuid(
                            uuid4()
                        )
                    }
                ),
            }
        },
    )
    if place == "refresh":
        await local.refresh()
    elif place == "update":
        await local.update({"$set": {"fixed": "g"}})
    elif place == "rollback":
        local.beanie_state.rollback()
    elif place == "validate_self":
        await local.validate_self()
    else:
        await local.fetch_all_links()
    tag = local.tag
    return {
        "title": local.title,
        "nick": local.nick,
        "secret": local.secret,
        "fixed": local.fixed,
        "tag": (
            "fetched " + tag.name
            if isinstance(tag, Tag)
            else "link " + ("t2" if tag.ref.id == t2.id else "t1")
        ),
        "members": len(local.members),
        "revision_changed": local.beanie_revision_id != revision_before,
        "changed_after": local.beanie_state.is_changed,
    }


def row(**cells):
    base = {
        "title": "out",
        "nick": "",
        "secret": "",
        "fixed": "g",
        "tag": "link t2",
        "members": 0,
        "revision_changed": True,
        "changed_after": False,
    }
    return {**base, **cells}


# what each place carries over today, cell by cell
TABLE = {
    # the stored row wins (also the frozen field and the revision), the
    # excluded field is lost, a loaded back list is kept
    "refresh": row(members=1),
    # as refresh (with no local edits: update() refuses unsaved changes), but
    # the loaded back list is kept
    "update": row(members=1),
    # the snapshot wins: stored changes are not read, the excluded field is
    # kept, the frozen field is not touched; a fetched link whose snapshot
    # points to the same document stays fetched, a loaded back list is kept.
    "rollback": row(
        title="o",
        secret="local-secret",
        fixed="f",
        tag="fetched t1",
        members=1,
        revision_changed=False,
    ),
    # nothing is read from the database: local edits stay and stay unsaved,
    # the validator of a field runs (nick is stripped)
    "validate_self": row(
        title="local",
        nick="x",
        secret="local-secret",
        fixed="f",
        tag="fetched t1",
        members=1,
        revision_changed=False,
        changed_after=True,
    ),
    # only the links are read (the document was loaded with them unfetched):
    # the stored tag and the back list come fetched, nothing else changes
    "fetch_all_links": row(
        title="local",
        nick="  x  ",
        secret="local-secret",
        fixed="f",
        tag="fetched t2",
        members=1,
        revision_changed=False,
        changed_after=True,
    ),
}

# the tag cell when the stored row points to the same tag: refresh and update
# keep the fetched link (one rule, refresh.py; its list branch is pinned in
# tests/refresh_2016, which has a list of links)
SAME_TAG = {
    "refresh": "fetched t1",
    "update": "fetched t1",
    "rollback": "fetched t1",
    "validate_self": "fetched t1",
    "fetch_all_links": "fetched t1",
}

PLACES = list(TABLE)


@pytest.mark.parametrize("place", PLACES)
async def test_what_a_place_carries_over(database, place):
    assert await run_place(place) == TABLE[place]


@pytest.mark.parametrize("place", PLACES)
async def test_a_stored_link_to_the_same_document(database, place):
    assert (await run_place(place, same_tag=True))["tag"] == SAME_TAG[place]


async def test_validate_self_puts_the_validated_values_on_the_object(database):
    """The one cell of validate_self that the table scenario does not reach:
    the object takes the validated copy (the validator of the field strips
    the blanks), the excluded field comes from the object."""
    owner = await Owner(title="o", secret="s").insert()
    owner.nick = "  x  "
    owner.secret = "kept"
    await owner.validate_self()
    assert owner.nick == "x"
    assert owner.secret == "kept"
