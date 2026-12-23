"""BEANI-2048 (BEANI-1159, step B): four places describe a model and each
reads the settings of the class itself: the model reader (`from_models`,
`_models.py`), the description for the notebook container (`describe_models`,
`_description.py`) and the class builder for a database without models
(`build_documents`, `_builder.py`). The table `settings_readers.json` says,
for every setting of a Document, which of them reads it. A new setting fails
this test until somebody decides, on purpose, who reads it; a row that says
"read" while the source does not name the setting (or the other way round) is
a stale row. A name found in the source is the evidence, so a common word
(`name`, `indexes`) can match by chance: the row then says "yes" for a reason
the reader of the table must check."""

import json
import re
from pathlib import Path

import pytest

from beanie._odm.settings.document import DocumentSettings
from tests.support.process import REPOSITORY

REPO = REPOSITORY
TABLE = json.loads(
    Path(__file__).with_name("settings_readers.json").read_text("utf-8")
)
READERS = {
    "from_models": "beanie/platform/introspection/_models.py",
    "describe_models": "beanie/platform/introspection/_description.py",
    "build_documents": "beanie/platform/introspection/_builder.py",
    # the one reading of the settings of a class (BEANI-2049): from_models and
    # describe_models take them from here, so their own files may not name them
    "model_spec": "beanie/platform/introspection/_spec.py",
}
# the fields of the settings class (private attributes are not among them)
SETTINGS = sorted(DocumentSettings.model_fields)


def _names(path: str, setting: str) -> bool:
    text = (REPO / path).read_text("utf-8")
    return re.search(rf"\b{re.escape(setting)}\b", text) is not None


def test_every_setting_has_a_row_and_no_row_is_left_over():
    rows = set(TABLE["settings"])
    assert not set(SETTINGS) - rows, (
        f"A setting without a row in tests/ci/settings_readers.json: "
        f"{sorted(set(SETTINGS) - rows)}. Decide which of {sorted(READERS)} "
        "reads it."
    )
    assert not rows - set(SETTINGS), sorted(rows - set(SETTINGS))


def test_every_row_names_each_reader_with_yes_or_no():
    for setting, row in TABLE["settings"].items():
        assert set(row) == set(READERS), setting
        assert set(row.values()) <= {"yes", "no"}, setting


@pytest.mark.parametrize("setting", SETTINGS)
@pytest.mark.parametrize("reader", sorted(READERS))
def test_a_row_says_what_the_source_does(setting, reader):
    says = TABLE["settings"][setting][reader]
    reads = _names(READERS[reader], setting)
    assert (says == "yes") == reads, (
        f"{reader} {'names' if reads else 'does not name'} {setting} in "
        f"{READERS[reader]}, the table says {says!r}: fix the row (or the "
        "reader) in tests/ci/settings_readers.json"
    )
