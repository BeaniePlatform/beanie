"""The docstring of `Document.refresh()` names the rule for a list and a dict
that both sides changed: the local one is kept whole."""

from beanie import Document


def test_the_docstring_names_the_whole_list_and_dict_rule():
    text = " ".join((Document.refresh.__doc__ or "").split())
    assert "whole" in text
    assert "list" in text
    assert "push" in text
