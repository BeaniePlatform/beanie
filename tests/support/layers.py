"""The layer of a test: what it proves (Tests-rules.md section 3). A test file
has its layer from a `pytestmark` in the file or from the default of its
folder, listed here; the root conftest puts the folder default on the tests,
the guard (tests/support/rules.py) reads the same table."""

from collections.abc import Iterable, Mapping
from enum import StrEnum
from pathlib import Path, PurePosixPath

import pytest


class Layer(StrEnum):
    UNIT = "unit"
    FEATURE = "feature"
    SCENARIO = "scenario"
    CONTRACT = "contract"
    E2E = "e2e"
    BROWSER = "browser"
    VISUAL = "visual"


LAYER_NAMES = frozenset(layer.value for layer in Layer)
SLOW = "slow"

# The folders that hold one layer for all their files (path under tests/).
FOLDER_LAYERS: Mapping[str, Layer] = {
    "ci": Layer.CONTRACT,
    "docs_odm": Layer.SCENARIO,
    "docs_platform": Layer.SCENARIO,
}

# The heavy layers are subfolders of any area, found by the name of a folder on
# the path; they stay out of the default run through their markers.
HEAVY_FOLDER_MARKERS: Mapping[str, tuple[str, ...]] = {
    "process": (Layer.E2E.value, SLOW),
    "browser": (Layer.BROWSER.value, SLOW),
    "visual": (Layer.VISUAL.value, SLOW),
}


def folder_markers(folder: PurePosixPath) -> tuple[str, ...]:
    """The markers every test under `folder` (relative to tests/) gets."""
    markers: list[str] = []
    for index, part in enumerate(folder.parts):
        layer = FOLDER_LAYERS.get(
            PurePosixPath(*folder.parts[: index + 1]).as_posix()
        )
        if layer is not None:
            markers.append(layer.value)
        markers.extend(HEAVY_FOLDER_MARKERS.get(part, ()))
    return tuple(dict.fromkeys(markers))


def apply_folder_markers(items: Iterable[pytest.Item], tests: Path) -> None:
    """The collection hook of the root conftest: every test under tests/ gets
    the markers of its folder."""
    for item in items:
        if tests in item.path.parents:
            relative = item.path.parent.relative_to(tests)
            for marker in folder_markers(PurePosixPath(relative.as_posix())):
                item.add_marker(marker)
