"""The pages say how a saved query that reads or writes a collection the person may not open is treated."""

from tests.support.process import REPOSITORY


def _page(name: str) -> str:
    text = (REPOSITORY / "docs" / "batteries" / name).read_text("utf-8")
    return " ".join(text.split())


def test_the_mcp_page_says_joins_and_write_targets_count() -> None:
    page = _page("mcp-tools.md")
    assert (
        "A saved query that reads or writes a collection you may not use is "
        "not listed, shown, deleted or run, and cannot be saved" in page
    )
    assert (
        "A join inside the pipeline and the target of `$out` or `$merge` "
        "count like the main collection." in page
    )


def test_the_mcp_page_says_a_write_stage_is_never_saved() -> None:
    assert (
        "A query with a write stage (`$out`, `$merge`) is never saved: it is "
        'refused with "queries only read".' in _page("mcp-tools.md")
    )


def test_the_mcp_page_says_the_name_of_a_closed_query_cannot_be_reused() -> (
    None
):
    assert (
        "Saving a name that one of your own queries on such a collection "
        "still holds is refused with \"the name 'x' cannot be used\"; choose "
        "another name." in _page("mcp-tools.md")
    )


def test_the_data_page_says_saving_a_name_again_has_an_exception() -> None:
    assert (
        "saving a name again replaces your own query, unless that query "
        "reads or writes a collection you may not open: then the save is "
        "refused with \"the name 'x' cannot be used\" and the query stays."
        in _page("admin-data.md")
    )


def test_the_data_page_says_where_the_panel_hides_such_a_query() -> None:
    assert (
        "The panel hides a query that reads or writes (a join, `$out`, "
        "`$merge`) a collection you may not open from the list, the side "
        "list, `?use=` and delete, and a query that writes is never saved "
        "there." in _page("admin-data.md")
    )
