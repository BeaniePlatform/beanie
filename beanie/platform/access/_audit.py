"""
A record of what was asked of the database.

Every call through the data service produces one event, allowed or refused.
Events describe the request (operation, collection, filter, counts) and never
carry the documents that were read.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from beanie._codec.ejson import to_ejson
from beanie._time import utcnow


@dataclass(frozen=True, slots=True)
class AuditEvent:
    operation: str
    collection: str | None
    ok: bool
    detail: Mapping[str, Any] = field(default_factory=dict)
    affected: int | None = None
    error: str | None = None
    user: str | None = None
    at: dt.datetime = field(
        default_factory=utcnow,
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "at": self.at.isoformat(),
            "operation": self.operation,
            "collection": self.collection,
            "ok": self.ok,
            "detail": dict(self.detail),
            "affected": self.affected,
            "error": self.error,
            "user": self.user,
        }


class AuditSink(Protocol):
    def record(self, event: AuditEvent) -> None: ...


class MemoryAudit:
    """Keeps events in a list. Useful in tests and short sessions."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


class LogAudit:
    """Writes one JSON line per event to a logger."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._logger = logger or logging.getLogger("beanie.audit")

    def record(self, event: AuditEvent) -> None:
        level = logging.INFO if event.ok else logging.WARNING
        self._logger.log(level, json.dumps(to_ejson(event.to_dict())))


def stderr_audit() -> LogAudit:
    """
    One JSON line per request on stderr (stdout may carry protocol data).
    The audit owns its logger and handler: the shared logger `beanie.audit`
    and the root logger keep the level, handlers and propagation the
    application gave them.
    """
    logger = logging.Logger("beanie.audit.stderr", logging.INFO)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    return LogAudit(logger)
