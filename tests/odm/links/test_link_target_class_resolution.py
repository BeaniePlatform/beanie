"""The target class of a `Link` is read from the field once; a forward
reference (a class naming itself, or a name given as text) is looked up when a
value is checked."""

import pytest
from bson import DBRef, ObjectId
from pydantic import TypeAdapter

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Lock(Document):
    n: int = 0


class Door(Document):
    target: Link[Lock]


class Folder(Document):
    # a class naming itself: pydantic keeps the forward reference and it is
    # resolved at validation time
    parent: Link["Folder"] | None = None


def validate(model, value):
    return model.model_validate({"target": value, "_id": ObjectId()})


async def test_a_dbref_becomes_a_link_to_the_target_class():
    async with init(Lock, Door, skip_indexes=True):
        ref = DBRef("Lock", ObjectId())
        document = validate(Door, ref)
        assert isinstance(document.target, Link)
        assert document.target.document_class is Lock
        assert document.target.ref == ref


async def test_a_forward_reference_to_the_class_itself_is_resolved():
    async with init(Folder, skip_indexes=True):
        ref = DBRef("Folder", ObjectId())
        document = Folder.model_validate({"parent": ref})
        assert document.parent.document_class is Folder


async def test_a_forward_reference_outside_a_model_field_is_resolved():
    # Link["Lock"] used on its own, not as the field of a model
    async with init(Lock, skip_indexes=True):
        adapter = TypeAdapter(Link["Lock"])
        ref = DBRef("Lock", ObjectId())
        assert adapter.validate_python(ref).document_class is Lock
