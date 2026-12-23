"""
Many writes in one round trip.

    from beanie.bulk import BulkWriter, WriterResult
"""

from beanie._moved import publish
from beanie._odm.bulk import (
    BulkWriter,
    QueuedOperations,
    WriterResult,
)

__all__ = [
    "BulkWriter",
    "QueuedOperations",
    "WriterResult",
]

publish(__name__, __all__)
