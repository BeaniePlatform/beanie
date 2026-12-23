from enum import Enum, StrEnum

import pymongo


class SortDirection(int, Enum):
    """
    Sorting directions
    """

    ASCENDING = pymongo.ASCENDING
    DESCENDING = pymongo.DESCENDING


class InspectionStatuses(StrEnum):
    """
    Statuses of the collection inspection
    """

    FAIL = "FAIL"
    OK = "OK"


class ViewChange(StrEnum):
    """
    What `init_beanie` does when a view in the database is not the one the
    class declares (`on_view_change`)
    """

    RAISE = "raise"
    RECREATE = "recreate"
    WARN = "warn"


class ModelType(StrEnum):
    Document = "Document"
    View = "View"


class OnError(StrEnum):
    """How a find query handles stored rows that fail model validation."""

    STRICT = "strict"
    COLLECT = "collect"
