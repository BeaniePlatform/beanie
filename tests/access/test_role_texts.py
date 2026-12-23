"""Role summary text helpers (`clause`, `matches`, `summary`)."""

from __future__ import annotations

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._role_texts import clause, matches, summary

pytestmark = pytest.mark.unit


def test_clause_joins_data_rights_in_canonical_order() -> None:
    assert clause([]) == "has no right here."
    assert clause([Right.READ]) == "may view documents."
    assert (
        clause(
            [Right.EDIT, Right.READ, Right.QUERY, Right.HISTORY, Right.CREATE]
        )
        == "may view, query, add and change documents and see History."
    )
    assert clause([Right.HISTORY]) == "may see History."


def test_matches_filters_collection_names_by_matcher() -> None:
    names = ["orders", "products", "products_archive", "products_tmp"]
    assert matches(Prefix("products"), names) == [
        "products",
        "products_archive",
        "products_tmp",
    ]
    assert matches(Prefix("reports_"), names) == []
    assert matches(Name("orders"), names) == ["orders"]


def test_summary_for_selected_role_with_exclusions_and_tools() -> None:
    role = AccessRole(
        name="support",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"), Prefix("products"), Prefix("reports_")),
        exclude=(Name("orders_secret"),),
        rights={Right.READ, Right.QUERY, Right.EDIT, Right.ASSISTANT},
    )
    names = ["orders", "products", "products_archive", "products_tmp"]
    lines = summary(role, names)
    assert [(x.label, x.text, x.tone) for x in lines] == [
        ("Collection", "orders (1).", ""),
        ("Collection", "products... (every name that starts so) (3).", ""),
        (
            "reports_... (every name that starts so)",
            "matches no collection now; it does nothing until one appears.",
            "warn",
        ),
        ("Never", "orders_secret.", "warn"),
        ("Ceiling", "no-delete: may view, query and change documents.", ""),
        ("Tools", "may use the assistant.", ""),
    ]


def test_summary_for_all_and_non_sensitive_roles() -> None:
    all_role = AccessRole(
        name="all",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    assert summary(all_role)[0].text == "every collection."

    ns_role = AccessRole(
        name="ns",
        mode=Mode.READ_ONLY,
        collections=Collections.NON_SENSITIVE,
        rights={Right.READ},
    )
    lines = summary(ns_role, ["a", "b", "c"], free={"a", "b"})
    assert lines[0].text == "every collection without sensitive data (2)."


def test_the_direct_notebook_adds_the_danger_line_when_given() -> None:
    role = AccessRole(
        name="nb",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    lines = summary(role, notebook_line="May open a notebook.")
    assert (lines[-1].label, lines[-1].text, lines[-1].tone) == (
        "Notebook",
        "May open a notebook.",
        "danger",
    )


def test_without_a_line_the_notebook_right_adds_nothing() -> None:
    role = AccessRole(
        name="nb",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    assert all(line.label != "Notebook" for line in summary(role))


def test_clause_reads_a_one_shot_iterator_whole() -> None:
    rights = (r for r in [Right.READ, Right.QUERY, Right.EDIT])
    assert clause(rights) == "may view, query and change documents."


def test_clause_keeps_documents_with_the_document_rights_before_history() -> (
    None
):
    assert clause([Right.READ, Right.HISTORY]) == (
        "may view documents and see History."
    )
    assert clause([Right.READ, Right.QUERY, Right.HISTORY, Right.EDIT]) == (
        "may view, query and change documents and see History."
    )


def test_summary_names_the_rights_of_administration() -> None:
    role = AccessRole(
        name="boss",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={
            Right.READ,
            Right.MANAGE_USERS,
            Right.MANAGE_TOKENS,
            Right.APPROVE_ACCOUNTS,
        },
    )
    lines = summary(role)
    assert (lines[-1].label, lines[-1].text, lines[-1].tone) == (
        "Administration",
        "may manage users, manage tokens and approve accounts.",
        "danger",
    )


def test_summary_without_administration_rights_has_no_such_line() -> None:
    role = AccessRole(
        name="r",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    assert all(line.label != "Administration" for line in summary(role))
