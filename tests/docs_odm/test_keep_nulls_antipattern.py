"""The page of state management says that `keep_nulls = False` with a default
that is not `None` is an anti-pattern, shows what happens and what to do
instead (BEANI-514, decision A of Roman, question 135): the behavior stays,
the page describes it."""

from beanie import Document
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "state-management.md"


class Off(Document):
    a: int | None = 1
    c: int | None = 2

    class Settings:
        name = "keep_nulls_antipattern_514_off"
        use_state_management = True
        state_management_save_previous = True
        keep_nulls = False


class OffWithNone(Document):
    a: int | None = None
    c: int | None = 2

    class Settings:
        name = "keep_nulls_antipattern_514_none"
        use_state_management = True
        state_management_save_previous = True
        keep_nulls = False


def test_the_page_has_the_section_and_its_three_parts():
    text = PAGE.read_text()
    assert (
        "### Anti-pattern: `keep_nulls = False` with a default that is not `None`"
        in text
    )
    section = text.split("### Anti-pattern: `keep_nulls = False`", 1)[1]
    section = section.split("\n## ", 1)[0].split("\n### ", 1)[0]
    assert "doc.a = None" in section
    assert "doc.a   # 1" in section
    assert "a: int | None = None" in section
    assert "keep_nulls = True" in section


async def test_a_none_that_is_left_out_of_the_row_comes_back_as_the_default(
    fresh,
):
    """The example of the page: what the section says is what happens."""
    await fresh(Off)
    doc = await Off().insert()
    doc.a = None
    await doc.save_changes()
    assert doc.a == 1


async def test_the_default_none_keeps_what_the_application_set(fresh):
    """What the page says to do instead."""
    await fresh(OffWithNone)
    doc = await OffWithNone(a=5).insert()
    doc.a = None
    await doc.save_changes()
    assert doc.a is None
    assert doc.beanie_state.previous_changes() == {"a": None}
