"""The page of find says that `find_all()` takes `fetch_links` (BEANI-783):
the line that said it has none was wrong."""

from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "find.md"


def test_the_page_does_not_say_that_find_all_has_no_fetch_links():
    text = PAGE.read_text(encoding="utf8")
    assert "`find_all()` has no `fetch_links`" not in text


def test_the_page_says_that_find_all_takes_fetch_links():
    text = PAGE.read_text(encoding="utf8")
    assert "`find_all()` takes `fetch_links`" in text
