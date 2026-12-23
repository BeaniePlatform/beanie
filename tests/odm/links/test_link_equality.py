"""Two links are equal when they have the same class and the same id: the
reference (collection and database) does not count. `hash()` follows. The
comparison works before `init_beanie`, and a foreign value is never equal and
never raises."""

import pytest
from bson import DBRef, ObjectId
from pydantic import BaseModel

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Lock(Document):
    """Not initialized unless a test says so."""

    n: int = 0


class Key(Document):
    n: int = 0


class Car(Document):
    plate: str = ""


class Door(Document):
    lock: Link[Lock]


class LockHolder(BaseModel):
    lock: Link[Lock]


def waiting_link(ident=None):
    """A link made from a bare id before Lock is initialized."""
    ident = ObjectId() if ident is None else ident
    return LockHolder.model_validate({"lock": ident}).lock, ident


def test_a_link_has_its_reference_and_its_class():
    dbref = DBRef("locks", ObjectId())
    link = Link(dbref, Lock)
    assert link.ref is dbref
    assert link.document_class is Lock
    assert link.to_ref() is dbref
    back = BackLink(Lock)
    assert back.document_class is Lock
    assert not hasattr(back, "id")


def test_link_equality_hash_and_text():
    ident = ObjectId()
    one = Link(DBRef("locks", ident), Lock)
    same = Link(DBRef("locks", ident), Lock)
    assert one == same
    assert hash(one) == hash(same)
    assert len({one, same}) == 1
    assert {one: 1}[same] == 1
    assert one != Link(DBRef("locks", ObjectId()), Lock)
    assert one != Link(DBRef("locks", ident), Key)
    # the reference does not count: class and id do
    assert one == Link(DBRef("other", ident), Lock)
    assert one != "x"
    assert (one == None) is False
    assert one != DBRef("locks", ident)
    assert repr(one) == f"Link(Lock, DBRef('locks', ObjectId('{ident}')))"


def test_backlink_equality_hash_and_text():
    assert BackLink(Car) == BackLink(Car)
    assert hash(BackLink(Car)) == hash(BackLink(Car))
    assert BackLink(Car) != BackLink(Key)
    assert BackLink(Car) != "x"
    assert BackLink(Car) != Link(DBRef("c", ObjectId()), Car)
    assert len({BackLink(Car), BackLink(Car)}) == 1
    assert repr(BackLink(Car)) == "BackLink(Car)"


async def test_documents_with_equal_links_are_equal():
    async with init(Lock, Door):
        dbref = DBRef("Lock", ObjectId())
        first = Door(lock=Link(dbref, Lock))
        second = Door(lock=Link(dbref, Lock))
        assert first.lock == second.lock
        other = Door(lock=Link(DBRef("Lock", ObjectId()), Lock))
        assert first.lock != other.lock


def test_the_class_counts_and_the_reference_does_not():
    ident = ObjectId()
    one = Link(DBRef("link_equal_a", ident), Lock)
    assert one == Link(DBRef("link_equal_b", ident, "db"), Lock)
    assert hash(one) == hash(Link(DBRef("link_equal_b", ident, "db"), Lock))
    assert one != Link(DBRef("link_equal_a", ident), Key)


def test_a_link_by_id_equals_a_link_with_a_reference_of_the_same_id():
    ident = ObjectId()
    waiting, _ = waiting_link(ident)
    assert waiting == Link(DBRef("link_equal_a", ident), Lock)
    assert hash(waiting) == hash(Link(DBRef("link_equal_a", ident), Lock))


def test_comparing_decides_by_class_and_id_without_init():
    first, ident = waiting_link()
    second, _ = waiting_link(ident)
    assert first == second
    assert first == Link(DBRef("anywhere", ident), Lock)
    other, _ = waiting_link()
    assert first != other


def test_comparing_with_a_foreign_value_is_false_not_an_error():
    link, _ = waiting_link()
    assert (link == "x") is False
    assert (link == None) is False


def test_hash_decides_by_class_and_id_without_init():
    link, ident = waiting_link()
    other, _ = waiting_link(ident)
    assert hash(link) == hash(other)
    assert len({link, other}) == 1
