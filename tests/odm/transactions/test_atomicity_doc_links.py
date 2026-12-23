"""The pages that describe a write say where it is atomic and where it is not
by linking to docs/odm/atomicity.md, and every link points at a heading that
exists."""

import re

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

DOCS = REPOSITORY / "docs" / "odm"
LINK = re.compile(r"\((atomicity|multi-doc-atomicity)\.md(?:#([a-z0-9-]+))?\)")


def _anchors(text: str) -> set[str]:
    return {
        re.sub(r"[^a-z0-9 -]", "", line.lstrip("#").strip().lower()).replace(
            " ", "-"
        )
        for line in text.splitlines()
        if line.startswith("#")
    }


@pytest.mark.parametrize("page", ["update.md", "delete.md"])
def test_the_page_links_to_the_atomicity_page(page: str) -> None:
    assert LINK.search((DOCS / page).read_text(encoding="utf-8")), page


@pytest.mark.parametrize(
    "page",
    [
        "update.md",
        "delete.md",
        "insert.md",
        "find.md",
        "atomicity.md",
        "multi-doc-atomicity.md",
    ],
)
def test_every_link_to_the_atomicity_page_points_at_a_heading(
    page: str,
) -> None:
    anchors_by_target = {
        target: _anchors((DOCS / f"{target}.md").read_text(encoding="utf-8"))
        for target in ("atomicity", "multi-doc-atomicity")
    }
    for match in LINK.finditer((DOCS / page).read_text(encoding="utf-8")):
        target, anchor = match.group(1), match.group(2)
        if anchor:
            assert anchor in anchors_by_target[target], (page, target, anchor)
