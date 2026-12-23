"""A link, a back link and a document that holds a link survive `copy`,
`deepcopy` and `pickle` with their class and their reference."""

import copy
import pickle

import pytest
from bson import DBRef, ObjectId

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Lock(Document):
    n: int = 0


class Door(Document):
    lock: Link[Lock] | None = None


def test_copy_and_pickle_of_a_link():
    link = Link(DBRef("Lock", ObjectId()), Lock)
    for other in (
        copy.copy(link),
        copy.deepcopy(link),
        pickle.loads(pickle.dumps(link)),
    ):
        assert type(other) is Link
        assert other.ref == link.ref
        assert other.document_class is Lock


def test_copy_and_pickle_of_a_backlink():
    back = BackLink(Door)
    for other in (
        copy.copy(back),
        copy.deepcopy(back),
        pickle.loads(pickle.dumps(back)),
    ):
        assert type(other) is BackLink
        assert other.document_class is Door


async def test_copy_and_pickle_of_a_document_with_an_unfetched_link():
    async with init(Lock, Door):
        door = Door(lock=Link(DBRef("Lock", ObjectId()), Lock))
        for other in (copy.deepcopy(door), pickle.loads(pickle.dumps(door))):
            assert isinstance(other.lock, Link)
            assert other.lock.ref == door.lock.ref
