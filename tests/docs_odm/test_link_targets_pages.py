"""BEANI-2328, row 977 (decision B of Roman): the pages say the rule "every
class that a link points to must be listed" and no page says that a class that
is not listed fails "at first use". The changelog has a BREAKING entry."""

import re

from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"
RULE = "every class that a link points to must be listed"


def _text(*parts: str) -> str:
    return DOCS.joinpath(*parts).read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_the_relations_page_states_the_rule():
    assert RULE in _flat(_text("odm", "relations.md")).lower()


def test_the_migration_guide_states_the_rule():
    assert RULE in _flat(_text("project", "migrating-from-2x.md")).lower()


def test_the_migration_guide_does_not_say_init_passes_for_an_unlisted_target():
    text = _flat(_text("project", "migrating-from-2x.md"))
    assert "init_beanie still passes" not in text
    assert "init_beanie passed, the first use raised" not in text
    assert "init_beanie passes; the first use" not in text


def test_the_guide_gives_the_class_link_case_with_its_new_result():
    text = _text("project", "migrating-from-2x.md")
    section = text.split("### A link to a class not given to init_beanie")[
        1
    ].split("\n### ")[0]
    assert "Link[Pet]" in section or "Link[Owner]" in section
    assert "LinkTargetNotListedError" in section


def test_the_changelog_links_to_the_migration_guide():
    text = _text("project", "changelog.md")
    assert "migrating-from-2x.md" in text
