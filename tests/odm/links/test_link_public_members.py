"""What a `Link` and a `BackLink` offer to a user: the one dump shape is the
dump of the model, so neither has a `to_dict`, and the plumbing that hands the
database of a document to its links is private."""

import pytest
from bson import DBRef, ObjectId

from beanie import Document
from beanie.fields import BackLink, Link

pytestmark = pytest.mark.unit


class Door(Document):
    height: int = 200


class Window(Document):
    width: int = 100


def link_to_a_door() -> Link[Door]:
    return Link(DBRef("Door", ObjectId()), Door)


@pytest.mark.parametrize("kind", [Link, BackLink])
def test_neither_a_link_nor_a_back_link_has_a_to_dict(kind):
    assert not hasattr(kind, "to_dict")


def test_a_link_cannot_be_asked_for_a_to_dict():
    with pytest.raises(AttributeError, match="no attribute 'to_dict'"):
        link_to_a_door().to_dict()


def test_a_back_link_cannot_be_asked_for_a_to_dict():
    with pytest.raises(AttributeError, match="no attribute 'to_dict'"):
        BackLink(Door).to_dict()


def test_the_database_of_a_document_is_handed_to_a_link_privately():
    assert not hasattr(Link, "remember_database")
    assert not hasattr(link_to_a_door(), "remember_database")


def test_the_public_methods_of_a_link_are_the_documented_ones():
    public = {name for name in vars(Link) if not name.startswith("_")}
    assert public == {
        "fetch",
        "fetch_one",
        "fetch_many",
        "fetch_list",
        "to_ref",
        "ref",
    }
