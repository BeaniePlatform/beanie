"""The committed per-package floors (BEANI-1845)."""

import json

from tests.ci import coverage_check as check
from tests.support.process import REPOSITORY

ROOT = REPOSITORY


def committed_floors() -> dict[str, float]:
    return json.loads(
        (ROOT / "tests" / "ci" / "coverage_floors.json").read_text(
            encoding="utf-8"
        )
    )


def test_committed_floors_are_valid_and_name_exactly_the_packages():
    floors = committed_floors()
    check.validate_floors(floors)
    assert set(floors) == check.discover_packages(ROOT / "beanie")


def test_every_floor_is_the_target_of_the_rule():
    # the rule is 95 percent per package; a lower floor needs a word of Roman
    # and a place in this test
    floors = committed_floors()
    assert floors == {name: check.TARGET for name in floors}
