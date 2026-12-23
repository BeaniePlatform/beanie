"""The pages `find.md` and `delete.md` say that a write query that is built and
never awaited gives a `RuntimeWarning` when it is freed (the behavior is
tested in tests/odm/queries/description/test_unawaited_write_queries.py)."""

from tests.support.process import REPOSITORY

ODM_PAGES = REPOSITORY / "docs" / "odm"


def test_the_pages_say_that_a_dropped_write_query_warns():
    find = (ODM_PAGES / "find.md").read_text(encoding="utf-8")
    delete = (ODM_PAGES / "delete.md").read_text(encoding="utf-8")

    assert "created and never awaited (use await)" in find
    assert "gives a `RuntimeWarning` when it is freed" in delete
