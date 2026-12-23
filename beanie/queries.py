"""
Query objects and what is passed to a query call.

    from beanie.queries import FindMany, SortDirection, UpdateResponse

The classes that a query call returns (`Product.find(...)`, `Product.update_one`
...) are public here: annotate a variable with them. Every other query class
stays private.
"""

from beanie._moved import publish
from beanie._odm.enums import (
    OnError,
    SortDirection,
)
from beanie._odm.queries.aggregation import (
    AggregationQuery,
)
from beanie._odm.queries.delete import (
    DeleteMany,
    DeleteOne,
)
from beanie._odm.queries.find.many import (
    FindMany,
)
from beanie._odm.queries.find.one import (
    FindOne,
)
from beanie._odm.queries.find.paginate import Page
from beanie._odm.queries.find_options import (
    FindOneOptions,
    FindOptions,
    ReadOptions,
    ScopedAggregateOptions,
    ScopedDistinctOptions,
    ScopeOptions,
)
from beanie._odm.queries.frame import (
    Frame,
)
from beanie._odm.queries.pipeline import FrameBucketBy, FrameGroupBy
from beanie._odm.queries.replace import (
    ReplaceOne,
)
from beanie._odm.queries.result import ReadResult, RowError
from beanie._odm.queries.scope import scope_stages
from beanie._odm.queries.update import (
    UpdateMany,
    UpdateOne,
    UpdateResponse,
)

__all__ = [
    "AggregationQuery",
    "DeleteMany",
    "DeleteOne",
    "FindMany",
    "FindOneOptions",
    "FindOptions",
    "FindOne",
    "Frame",
    "FrameBucketBy",
    "FrameGroupBy",
    "OnError",
    "Page",
    "ReadOptions",
    "ReadResult",
    "ReplaceOne",
    "RowError",
    "ScopeOptions",
    "ScopedAggregateOptions",
    "ScopedDistinctOptions",
    "SortDirection",
    "UpdateMany",
    "UpdateOne",
    "UpdateResponse",
    "scope_stages",
]

publish(__name__, __all__)
