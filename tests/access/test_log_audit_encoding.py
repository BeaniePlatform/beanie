"""The log line of an audit event is JSON written the way the rest of the
platform writes it: a date or an id is plain text, and a value that has no
JSON form is a loud error, never a guess made with `str`."""

from __future__ import annotations

import datetime as dt
import io
import json
import logging

import pytest
from bson import ObjectId

from beanie.platform.access._audit import AuditEvent, LogAudit

pytestmark = pytest.mark.unit


class _Opaque:
    def __str__(self) -> str:
        return "opaque-guess"


def _logger(stream: io.StringIO, name: str) -> logging.Logger:
    logger = logging.Logger(name, logging.INFO)
    logger.addHandler(logging.StreamHandler(stream))
    return logger


def test_the_ids_and_dates_of_an_event_are_plain_text_in_the_line() -> None:
    stream = io.StringIO()
    found = ObjectId()
    LogAudit(_logger(stream, "beanie.audit.test_plain")).record(
        AuditEvent(
            "find",
            "orders",
            True,
            detail={
                "ids": [found],
                "since": dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC),
            },
        )
    )
    line = json.loads(stream.getvalue())
    assert line["detail"]["ids"] == [str(found)]
    assert line["detail"]["since"] == "2026-01-02T03:04:05.000Z"


def test_a_value_with_no_json_form_is_refused_not_turned_into_text() -> None:
    stream = io.StringIO()
    audit = LogAudit(_logger(stream, "beanie.audit.test_opaque"))
    with pytest.raises(TypeError):
        audit.record(
            AuditEvent("find", "orders", True, detail={"x": _Opaque()})
        )
    assert "opaque-guess" not in stream.getvalue()
