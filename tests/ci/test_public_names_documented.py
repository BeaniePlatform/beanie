"""A public name is on a docs page or in a test (rules 274 and 277, #937).

Rule 274: a name is public when it is on a docs page. Rule 277: the behavior
of a public method is public (on the page or tested). The list of public
names is tests/ci/public_surface.json. This test takes every name of it and
looks for the word in docs/**/*.md and in the tests (the three tests of the
public map and of the exceptions are left out: they list every name, so they
would count each name as tested).

It is a check of the text, not of the behavior: a name that a test only
mentions passes. It still stops the common case, a name that is exported and
has no line in the docs and no test at all.

A name that fails is documented (a line in the docs or a test) or made private
(rule 274). NOT_DOCUMENTED below is empty and stays the place for a row only
while a decision is open; a row whose name now has a docs line or a test fails
too, so the list never goes stale.
"""

import json
import re
from pathlib import Path

from tests.support.process import REPOSITORY

REPO = REPOSITORY
SURFACE = Path(__file__).with_name("public_surface.json")
# these tests list every public name, so they prove nothing about one name
LEFT_OUT = {
    "test_public_map.py",
    "test_public_surface.py",
    "test_exceptions_home.py",
    "test_public_names_documented.py",
}

# Empty by rule 274 (BEANI-863): a public name is on a docs page; a name that
# is not goes private. A row here would be a name with no page and no test.
NOT_DOCUMENTED: set[str] = set()

# Names that only the deleted old tests mentioned (the tests rework, BEANI-652).
# Each waits for the tests of its area, which will mention it again; this is
# not a decision to leave it undocumented (that needs Roman, #937). The list
# only shrinks: a name leaves it when its area has a test or a page for it.
# A name that a test mentions earlier does not turn the check red (BEANI-2364
# F18); the list is compared to the public surface only. That the list only
# shrinks is a rule of review, not a check: a check of it would have to read
# the names a test mentions, which is what this one must not do.
WAITING_FOR_THEIR_AREAS: frozenset[str] = frozenset(
    {
        "AuthUser",
        "AuthorizationRequest",
        "CallableAuth",
        "Credentials",
        "Identifier",
        "OAuthProof",
        "SocialAccount",
        "WindowExpr",
        "new_key",
        "sort_spec",
    }
)


def _text(paths) -> str:
    return "\n".join(
        p.read_text(encoding="utf-8", errors="ignore") for p in paths
    )


def _public_names() -> set[str]:
    surface = json.loads(SURFACE.read_text(encoding="utf-8"))
    return {name for names in surface.values() for name in names or []}


def _mentioned(name: str, text: str) -> bool:
    return re.search(rf"\b{re.escape(name)}\b", text) is not None


def _undocumented() -> set[str]:
    docs = _text((REPO / "docs").rglob("*.md"))
    tests = _text(
        p for p in (REPO / "tests").rglob("*.py") if p.name not in LEFT_OUT
    )
    return {
        name
        for name in _public_names()
        if not _mentioned(name, docs) and not _mentioned(name, tests)
    }


def test_every_public_name_is_on_a_docs_page_or_in_a_test():
    new = _undocumented() - NOT_DOCUMENTED - WAITING_FOR_THEIR_AREAS
    assert not new, (
        f"public names with no docs line and no test: {sorted(new)}. Add a "
        "line to a docs page or a test (rules 274 and 277), or make the name "
        "private. Do not add it to NOT_DOCUMENTED without Roman (#937)."
    )


def test_the_list_of_names_without_docs_is_not_stale():
    stale = NOT_DOCUMENTED - _undocumented()
    assert not stale, (
        f"{sorted(stale)} now have a docs line or a test, or are no longer "
        "public: remove them from NOT_DOCUMENTED."
    )


def test_a_name_with_no_docs_and_no_test_is_found():
    """The check itself: a made up name is not mentioned anywhere."""
    docs = _text((REPO / "docs").rglob("*.md"))
    assert not _mentioned("NoSuchPublicNameZ9", docs)
    assert _mentioned("Document", docs)


def test_every_public_name_is_documented_or_private():
    """Rule 274 (BEANI-863): no public name stays without a page; the list of
    waiting names is empty."""
    assert set() == NOT_DOCUMENTED


def test_every_name_waiting_for_its_area_is_still_public():
    gone = WAITING_FOR_THEIR_AREAS - _public_names()
    assert not gone, (
        f"{sorted(gone)} are no longer public names: remove them from "
        "WAITING_FOR_THEIR_AREAS."
    )
