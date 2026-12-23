"""The pages of docs/odm use the current names of Beanie 3, not the 2.x name
`get_collection_name()` that warns (BEANI-2360 F33). The one place that shows
an old name is the table of `names-of-a-model.md`; a table row starts with
`|`."""

from tests.support.process import REPOSITORY

PAGES = REPOSITORY / "docs" / "odm"


def test_no_page_calls_get_collection_name_outside_a_table():
    pages = sorted(PAGES.glob("*.md"))
    assert pages
    calls = [
        f"{page.name}: {line}"
        for page in pages
        for line in page.read_text(encoding="utf8").splitlines()
        if "get_collection_name(" in line and not line.startswith("|")
    ]
    assert calls == []
