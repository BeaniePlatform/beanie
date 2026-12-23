from typing import TYPE_CHECKING, Any, cast

from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.bulk import BulkWriter

if TYPE_CHECKING:
    from beanie.documents import Document


class BulkWriterModelInterface:
    """
    `bulk_writer()` for classes whose instances can be queued into a
    `BulkWriter` - `Document`. Not `View`: a view is a
    read-only, materialized aggregation result, nothing to bulk-write.
    """

    @classmethod
    def bulk_writer(
        cls,
        *,
        session: AsyncClientSession | None = None,
        ordered: bool = True,
        bypass_document_validation: bool | None = False,
        comment: Any | None = None,
    ) -> BulkWriter:
        """
        Create a `BulkWriter` bound to this document model.
        """
        return BulkWriter(
            object_class=cast("type[Document]", cls),
            session=session,
            ordered=ordered,
            bypass_document_validation=bypass_document_validation,
            comment=comment,
        )
