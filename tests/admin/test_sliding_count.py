"""Unit tests for `beanie._sliding.SlidingCount`."""

from __future__ import annotations

import time

import pytest

from beanie._sliding import SlidingCount
from beanie.notebook._container.relay import Relay, Target, _Session
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.unit

WINDOW = 0.2


def test_nothing_happened_is_zero() -> None:
    assert SlidingCount(WINDOW).count() == 0


def test_the_events_of_the_window_are_counted() -> None:
    seen = SlidingCount(60.0)
    seen.add()
    seen.add()
    assert seen.count() == 2


def test_an_event_older_than_the_window_is_forgotten_and_a_newer_one_stays() -> (
    None
):
    seen = SlidingCount(WINDOW)
    seen.add()
    time.sleep(WINDOW * 0.6)
    seen.add()
    assert seen.count() == 2
    time.sleep(WINDOW * 0.6)  # the first is older than the window now
    assert seen.count() == 1
    time.sleep(WINDOW * 0.6)
    assert seen.count() == 0


def test_only_the_newest_events_are_kept_when_a_cap_is_given() -> None:
    seen = SlidingCount(60.0, newest=3)
    for _ in range(10):
        seen.add()
    assert seen.count() == 3


def test_oldest_on_empty_window_is_none() -> None:
    assert SlidingCount(WINDOW).oldest() is None


def test_oldest_returns_earliest_timestamp_and_advances_as_entries_expire() -> (
    None
):
    seen = SlidingCount(WINDOW)
    before_first = time.monotonic()
    seen.add()
    after_first = time.monotonic()
    first = seen.oldest()
    assert first is not None
    assert before_first <= first <= after_first
    time.sleep(WINDOW * 0.6)
    before_second = time.monotonic()
    seen.add()
    after_second = time.monotonic()
    assert seen.oldest() == first
    assert seen.count() == 2
    time.sleep(WINDOW * 0.6)
    second = seen.oldest()
    assert second is not None
    assert before_second <= second <= after_second
    assert seen.count() == 1
    time.sleep(WINDOW * 0.6)
    assert seen.oldest() is None
    assert seen.count() == 0


def test_oldest_prunes_expired_entries_without_prior_count() -> None:
    seen = SlidingCount(WINDOW)
    seen.add()
    seen.add()
    seen.add()
    time.sleep(WINDOW + 0.05)
    assert seen.oldest() is None

    partial = SlidingCount(WINDOW)
    partial.add()
    time.sleep(0.02)
    partial.add()
    time.sleep(WINDOW + 0.05)
    before_live = time.monotonic()
    partial.add()
    after_live = time.monotonic()
    live = partial.oldest()
    assert live is not None
    assert before_live <= live <= after_live
    assert partial.count() == 1


def test_oldest_respects_newest_cap() -> None:
    seen = SlidingCount(60.0, newest=2)
    seen.add()
    first = seen.oldest()
    assert first is not None
    time.sleep(0.02)
    before_second = time.monotonic()
    seen.add()
    after_second = time.monotonic()
    time.sleep(0.02)
    seen.add()
    kept = seen.oldest()
    assert kept is not None
    assert kept > first
    assert before_second <= kept <= after_second
    assert seen.count() == 2


def test_relay_session_allows_connections_up_to_per_second_then_refuses_too_fast() -> (
    None
):
    relay = Relay(
        Target(((LOCALHOST, closed_port()),)),
        per_session=100,
        total=100,
        max_sessions=2,
        per_second=2,
    )
    session = _Session(relay, "session-rate", "alice")
    assert session._turned_away() is None
    assert session.stats.recent.count() == 1
    assert session._turned_away() is None
    assert session.stats.recent.count() == 2
    assert session._turned_away() == "too fast"
    assert session.stats.recent.count() == 2


def test_relay_session_allows_new_connections_after_rate_window_expires() -> (
    None
):
    relay = Relay(
        Target(((LOCALHOST, closed_port()),)),
        per_session=100,
        total=100,
        max_sessions=2,
        per_second=1,
    )
    session = _Session(relay, "session-expire", "alice")
    assert session._turned_away() is None
    assert session._turned_away() == "too fast"
    time.sleep(1.05)
    assert session._turned_away() is None
    assert session.stats.recent.count() == 1
