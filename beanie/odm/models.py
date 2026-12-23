from typing import Any

from pydantic import BaseModel

from beanie.odm.enums import InspectionStatuses


class InspectionError(BaseModel):
    """
    Inspection error details
    """

    document_id: Any
    error: str


class InspectionResult(BaseModel):
    """
    Collection inspection result
    """

    status: InspectionStatuses = InspectionStatuses.OK
    errors: list[InspectionError] = []
