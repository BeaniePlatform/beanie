"""
What a cell wrote to its real stdout and stderr, kept for `cell.done` and
told to the runner while the cell runs.

The login is wiped before the text is kept or forwarded, across the end of
a chunk too. Nothing here sends anything by itself: the supervisor gives
the buffer `send`, and `cell_of` says which cell runs (None between cells).
"""

from __future__ import annotations

import codecs
import time
from collections.abc import Callable
from typing import Any

from beanie.notebook._kernel.scrub import Scrubber
from beanie.notebook._kernel.values import cut_note

MAX_ITEMS = 2000  # items of captured text of one cell (not only bytes)
FORWARD_SECONDS = 0.05  # captured text goes to the runner this often


class OutputBuffer:
    def __init__(
        self,
        cell_of: Callable[[], str | None],
        send: Callable[[dict[str, Any]], None],
    ) -> None:
        self._cell_of = cell_of
        self._send = send
        self.left = 0
        self.limit = 0
        self.items: list[dict[str, Any]] = []
        # text not told to the runner yet, and when it was told last
        self.pending: dict[str, Any] | None = None
        self.forwarded = 0.0
        # every login of the session is wiped: the running cell may still
        # hold the client of an older one (the last few are kept)
        self.scrubbers: list[Scrubber] = []
        # the end of a stream that may be the start of the login (the next
        # piece may complete it)
        self.held: dict[str, str] = {}
        # one decoder for each stream: a character cut at the end of a chunk
        # is whole again with the next one
        self.decoders: dict[str, codecs.IncrementalDecoder] = {}

    def begin(self, limit: int) -> None:
        """A cell starts: nothing is kept yet, `limit` bytes may be."""
        self.items = []
        self.held = {}
        self.decoders = {}
        self.pending = None
        self.left = limit
        self.limit = limit

    def end(self) -> None:
        """The cell is over, whichever way: forget what it wrote."""
        self.items = []
        self.left = 0
        self.pending = None
        self.decoders = {}

    def on_raw(self, name: str, chunk: bytes) -> None:
        """Text the worker wrote to its real stdout or stderr: plain output.
        The login is wiped before the text is kept or forwarded, across the
        end of the last piece of the stream too."""
        if self._cell_of() is None or self.left <= 0:
            return
        room = self.left
        self.left -= len(chunk)
        decoder = self.decoders.get(name)
        if decoder is None:
            decoder = self.decoders[name] = codecs.getincrementaldecoder(
                "utf-8"
            )("replace")
        text = decoder.decode(chunk)
        scrubbers = self.scrubbers
        if scrubbers:
            text = self.held.pop(name, "") + text
            for scrubber in scrubbers:
                text = scrubber.text(text)
        if self.left <= 0:
            # the limit is reached: the wiped text is cut (never the other way
            # round: a cut inside the login would leave its start), and the
            # tails that were held are not shown, the cut note ends the output
            text = text.encode("utf-8")[:room].decode("utf-8", "replace")
            if scrubbers:
                # nothing more is kept, so nothing can complete a login that
                # the cut left half written at the end
                text = text[: len(text) - self.partial_tail(text)]
            self.held = {}
        elif scrubbers:
            keep = self.partial_tail(text)
            if keep:
                self.held[name] = text[len(text) - keep :]
                text = text[: len(text) - keep]
        self.store(name, text)

    def partial_tail(self, text: str) -> int:
        """How much of the end of `text` may start any login of the session."""
        return max(scrubber.partial_tail(text) for scrubber in self.scrubbers)

    def drain_held(self) -> None:
        """Put out what on_raw holds back, at the end of a cell: a start of
        the login that was never completed is plain text."""
        held, self.held = self.held, {}
        decoders, self.decoders = self.decoders, {}
        if self._cell_of() is None:
            return
        for name, decoder in decoders.items():
            if self.left <= 0:
                break  # the limit is reached: nothing more is kept
            rest = decoder.decode(b"", final=True)  # a cut character: a mark
            if rest:
                held[name] = held.get(name, "") + rest
        for name, text in held.items():
            self.store(name, text)

    def store(self, name: str, text: str) -> None:
        """Keep the (wiped) text for `cell.done` and forward it."""
        if not text and self.left > 0:
            return
        last = self.items[-1] if self.items else None
        if last is not None and last["name"] == name:
            # neighbours of one stream are one item, not one each
            if self.left <= 0:
                text += cut_note(self.limit, "bytes")
            last["text"] += text
        elif len(self.items) >= MAX_ITEMS:
            note = cut_note(MAX_ITEMS, "items")
            self.items.append({"type": "stream", "name": name, "text": note})
            self.left = 0  # nothing more is kept
            text = note
        else:
            if self.left <= 0:
                text += cut_note(self.limit, "bytes")
            self.items.append({"type": "stream", "name": name, "text": text})
        self.forward(name, text, force=self.left <= 0)

    def forward(self, name: str, text: str, *, force: bool) -> None:
        """Tell the runner what came, at most every `FORWARD_SECONDS`: the
        pieces in between are joined into one message."""
        pending = self.pending
        if pending is not None and pending["name"] != name:
            self.flush_pending()
            pending = None
        if pending is None:
            pending = self.pending = {
                "type": "stream",
                "name": name,
                "text": "",
            }
        pending["text"] += text
        now = time.monotonic()
        if force or now - self.forwarded >= FORWARD_SECONDS:
            self.flush_pending()

    def flush_at(self) -> float | None:
        """When `pending` is due to be forwarded, or None if nothing waits."""
        if self.pending is None or self._cell_of() is None:
            return None
        return self.forwarded + FORWARD_SECONDS

    def flush_if_due(self, now: float | None = None) -> None:
        """Forward `pending` once `FORWARD_SECONDS` have elapsed."""
        due = self.flush_at()
        if (
            due is not None
            and (time.monotonic() if now is None else now) >= due
        ):
            self.flush_pending()

    def flush_pending(self) -> None:
        pending, self.pending = self.pending, None
        if pending is None or self._cell_of() is None:
            return
        self.forwarded = time.monotonic()
        self._send(pending)
