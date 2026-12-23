"""BEANI-2271: the docs do not name the 2.x key (`deleted_at`, `revision_id`)
as the stored key by default. The default stored keys are `_deleted_at` and
`_revision_id` (BEANI-624 S4); the 2.x names are what `v2_compatibility=True`
stores. A mention of the bare name is allowed only in a sentence that says
the name is free for the user's own field, or that it is the 2.x name."""

import pathlib
import re

import pytest

from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"
# the pages that talk about 2.x on purpose, and the old articles
SKIPPED = {"changelog.md", "migrating-from-2x.md"}
BARE = re.compile(r"(?<![_.\w])(deleted_at|revision_id)\b")
ALLOWED = (
    "itself is free for your own field",
    "are never taken by Beanie, so they are free",
    "2.x name",
    "A field named `deleted_at` in such a collection is an ordinary field",
)


def _pages() -> list[pathlib.Path]:
    return [
        page
        for page in sorted(DOCS.rglob("*.md"))
        if page.name not in SKIPPED and "articles" not in page.parts
    ]


@pytest.mark.parametrize(
    "page", _pages(), ids=lambda page: page.relative_to(DOCS).as_posix()
)
def test_a_page_does_not_name_the_2x_key_as_the_default_one(page):
    wrong = [
        f"{number}: {line.strip()[:120]}"
        for number, line in enumerate(page.read_text().split("\n"), 1)
        if BARE.search(line) and not any(a in line for a in ALLOWED)
    ]
    assert not wrong, wrong
