import inspect

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from tests.support.bulk_writer import assert_empty_result
from tests.support.database import init

pytestmark = pytest.mark.contract


class Note(Document):
    title: str


async def test_empty_commit_after_clearing_operations_returns_empty_result() -> (
    None
):
    async with init(Note):
        writer = BulkWriter()
        await Note.insert_one(Note(title="first"), bulk_writer=writer)
        await Note.insert_one(Note(title="second"), bulk_writer=writer)
        assert len(writer.operations) == 2

        writer.operations.clear()
        assert len(writer.operations) == 0

        result = await writer.commit()
        assert_empty_result(result)
        assert await Note.find_all().to_list() == []


async def test_document_bulk_writer_classmethod_defaults_options_and_keyword_only() -> (
    None
):
    async with init(Note):
        writer = Note.bulk_writer()
        assert isinstance(writer, BulkWriter)
        assert writer.object_class is Note
        assert writer.ordered is True
        assert writer.session is None
        assert writer.bypass_document_validation is False
        assert writer.comment is None

        custom = Note.bulk_writer(
            ordered=False,
            bypass_document_validation=True,
            comment="tag",
        )
        assert isinstance(custom, BulkWriter)
        assert custom.object_class is Note
        assert custom.ordered is False
        assert custom.bypass_document_validation is True
        assert custom.comment == "tag"

        signature = inspect.signature(Note.bulk_writer)
        assert signature.parameters
        assert all(
            param.kind is inspect.Parameter.KEYWORD_ONLY
            for param in signature.parameters.values()
        )


def test_bulk_writer_add_operation_is_private() -> None:
    public_names = {
        name for name in dir(BulkWriter) if not name.startswith("_")
    }
    assert "add_operation" not in public_names
    assert callable(getattr(BulkWriter, "_add_operation", None))
