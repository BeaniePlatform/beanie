from dataclasses import replace
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.enums import InspectionStatuses
from beanie._odm.queries.scope import frame_scope, scope_filter
from beanie._odm.utils.query_checks import check_count
from beanie._odm.utils.stored_walk import validate_stored
from beanie.exceptions import QueryError

if TYPE_CHECKING:
    from beanie.documents import Document


class InspectionError(BaseModel):
    """
    Inspection error details
    """

    # the _id of the stored row, whatever type the model gives its id
    document_id: Any
    error: str


class InspectionResult(BaseModel):
    """
    Collection inspection result
    """

    status: InspectionStatuses = InspectionStatuses.OK
    errors: list[InspectionError] = []


def _rows_of(cls: type["Document"]) -> dict[str, Any]:
    """The filter of the rows that `cls` is checked against: a child of a
    class family checks its own class and its children (a neighbour's row
    does not fit it), a root or a class with no family checks every row. The
    deleted rows are checked too: they are stored."""
    conditions = scope_filter(cls, replace(frame_scope(cls), deleted="all"))
    return {"$and": conditions} if conditions else {}


async def inspect_collection(
    cls: type["Document"],
    session: AsyncClientSession | None = None,
    limit: int | None = None,
) -> InspectionResult:
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int):
            check_count("inspect_collection(limit=)", limit)
        elif limit < 0:
            raise QueryError(
                f"inspect_collection(limit=) must not be negative, got {limit}",
                hint="Pass 0, None, or a positive integer for limit.",
            )
    result = InspectionResult()
    cursor = cls.get_pymongo_collection().find(
        _rows_of(cls),
        session=session,
        limit=limit or 0,
    )
    async for raw_document in cursor:
        try:
            validate_stored(cls, raw_document)
        except ValidationError as error:
            result.status = InspectionStatuses.FAIL
            result.errors.append(
                InspectionError(
                    document_id=raw_document["_id"],
                    error=str(error),
                )
            )
    return result
