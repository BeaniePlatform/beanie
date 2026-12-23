"""The shape of a page of documents: long strings shortened, the size of the
answer bounded (the limits of the policy)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from beanie._codec.ejson import to_ejson
from beanie.platform.access._policy import Policy


class ResponseShaper:
    """
    Takes documents one by one, so a reader can stop reading as soon as the
    response limit cuts the page. `add` answers False for the document that
    does not fit (it is left out, and so is every later one).
    """

    def __init__(self, policy: Policy, *, whole_strings: bool) -> None:
        self._policy = policy
        self._whole_strings = whole_strings
        self._size = 0
        self._shortened = False
        self.documents: list[Any] = []
        self.cut = False

    def _shorten(self, value: Any) -> Any:
        limit = self._policy.max_string_len
        if (
            not self._whole_strings
            and isinstance(value, str)
            and len(value) > limit
        ):
            self._shortened = True
            return f"{value[:limit]}...[{len(value) - limit} more characters]"
        if isinstance(value, Mapping):
            return {key: self._shorten(inner) for key, inner in value.items()}
        if isinstance(value, list):
            return [self._shorten(inner) for inner in value]
        return value

    def add(self, document: Any) -> bool:
        item = self._shorten(document)
        self._size += len(json.dumps(to_ejson(item)))
        if self._size > self._policy.max_response_bytes:
            self.cut = True
            return False
        self.documents.append(item)
        return True

    @property
    def notes(self) -> list[str]:
        notes: list[str] = []
        if self._shortened:
            notes.append(
                "long strings were shortened to "
                f"{self._policy.max_string_len} characters"
            )
        if self.cut:
            notes.append(
                f"the result was cut at the response size limit "
                f"({self._policy.max_response_bytes} bytes)"
            )
            if not self.documents:
                notes.append(
                    "one document is larger than the response limit; "
                    "project only the fields you need"
                )
        return notes
