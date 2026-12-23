"""Unit tests for assistant rules: criticality checks, header context, and before/after diffs."""

from __future__ import annotations

from typing import Any

import pytest

from beanie.platform.admin import _assistant as a
from beanie.platform.mcp._toolbox import Toolbox

pytestmark = pytest.mark.unit


class StubToolbox(Toolbox):
    """Answers `call` from a script; a value that is an exception is raised."""

    def __init__(self, **answers: Any) -> None:
        self.answers = answers
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, dict(arguments)))
        answer = self.answers[name]
        if isinstance(answer, Exception):
            raise answer
        return answer


# --------------------------------------------------------------- Auto asks


@pytest.mark.parametrize(
    "arguments",
    [
        {"way": "query", "step": "delete", "filter": {"status": "open"}},
        {
            "way": "query",
            "step": "update",
            "many": True,
            "filter": {"status": "open"},
        },
        {"way": "object", "step": "insert", "documents": "not a list"},
        {
            "way": "object",
            "step": "insert",
            "documents": [{}] * (a.AUTO_LIMIT + 1),
        },
        {
            "way": "query",
            "step": "update",
            "update": {"$set": {"status": "done"}},
        },
        {"way": "query", "step": "replace", "filter": {"status": "open"}},
        {"way": "query", "step": "restore", "filter": {"status": "open"}},
        {"way": "object", "step": "restore", "filter": {"status": "open"}},
    ],
)
async def test_these_changes_are_never_made_alone(
    arguments: dict[str, Any],
) -> None:
    assert await a.is_critical(StubToolbox(), arguments) is True


async def test_a_small_insert_may_go_ahead() -> None:
    arguments = {
        "way": "object",
        "step": "insert",
        "documents": [{}] * a.AUTO_LIMIT,
    }
    assert await a.is_critical(StubToolbox(), arguments) is False


@pytest.mark.parametrize(
    "answer, critical",
    [
        ({"ok": True, "matched": 1}, False),
        ({"ok": True, "matched": a.AUTO_LIMIT}, False),
        ({"ok": True, "matched": a.AUTO_LIMIT + 1}, True),
        ({"ok": False, "matched": 1}, True),
        ({"ok": True, "matched": "many"}, True),
        ({"ok": True}, True),
        (RuntimeError("the dry run failed"), True),
    ],
)
async def test_an_update_goes_by_what_the_dry_run_says(
    answer: Any, critical: bool
) -> None:
    arguments = {
        "way": "query",
        "step": "update",
        "filter": {"status": "open"},
        "update": {},
    }
    toolbox = StubToolbox(change=answer)
    assert await a.is_critical(toolbox, arguments) is critical
    assert toolbox.calls[0][1]["dry_run"] is True


# ----------------------------------------------------------- the header line


def test_the_header_names_the_collection_and_the_filters() -> None:
    visible = {"orders", "notes"}
    found = a.context_line(
        "/c/orders?f=status%7Cis%7Cpaid&f=n%7Cgt%7C1&q=ann", visible
    )
    assert found == {
        "collection": "orders",
        "filters": ["status is paid", "n gt 1", "search 'ann'"],
    }
    assert a.context_line("/c/orders", visible) == {
        "collection": "orders",
        "filters": [],
    }


@pytest.mark.parametrize(
    "url", ["/", "/c", "/c/secret", "/admin/users", "/x/orders", ""]
)
def test_the_header_says_nothing_about_what_the_person_may_not_open(
    url: str,
) -> None:
    assert a.context_line(url, {"orders"}) is None


def test_the_header_keeps_five_filters_and_cuts_long_ones() -> None:
    url = "/c/orders?" + "&".join(f"f=x%7Cis%7C{'a' * 300}" for _ in range(9))
    found = a.context_line(url, {"orders"})
    assert found is not None
    assert len(found["filters"]) == 5
    assert all(len(f) <= 103 for f in found["filters"])


# ------------------------------------------------------- before and after


def test_a_set_adds_changes_and_leaves_what_is_the_same() -> None:
    before = {"name": "Ann", "age": 30, "town": "Rome"}
    rows = a._update_rows(
        before, {"$set": {"name": "Ann", "age": 31, "email": "a@b.c"}}
    )
    assert rows == [
        {"op": "change", "name": "age", "old": "30", "new": "31"},
        {"op": "add", "name": "email", "old": None, "new": '"a@b.c"'},
    ]


def test_an_unset_shows_what_goes_and_skips_what_is_not_there() -> None:
    rows = a._update_rows(
        {"first": 1, "second": 2}, {"$unset": {"first": "", "missing": ""}}
    )
    assert rows == [{"op": "remove", "name": "first", "old": "1", "new": None}]


def test_an_increment_shows_the_new_number_or_a_new_field() -> None:
    rows = a._update_rows({"views": 5}, {"$inc": {"views": 2, "fresh": 3}})
    assert rows == [
        {"op": "change", "name": "views", "old": "5", "new": "7"},
        {"op": "add", "name": "fresh", "old": None, "new": "3"},
    ]


@pytest.mark.parametrize(
    "update",
    [
        {"$inc": {"views": "two"}},
        {"$inc": {"views": True}},
        {"$rename": {"first": "second"}},
        {},
    ],
)
def test_an_update_the_card_cannot_draw_gives_nothing(
    update: dict[str, Any],
) -> None:
    assert a._update_rows({"views": 5, "label": "x"}, update) is None


def test_an_increment_of_a_field_that_is_not_a_number_gives_nothing() -> None:
    assert a._update_rows({"views": "five"}, {"$inc": {"views": 1}}) is None
    assert a._update_rows({"views": True}, {"$inc": {"views": 1}}) is None


def test_fields_are_listed_as_added_or_removed() -> None:
    assert a._field_rows({"views": 1}, "add") == [
        {"op": "add", "name": "views", "old": None, "new": "1"}
    ]
    assert a._field_rows({"views": 1}, "remove") == [
        {"op": "remove", "name": "views", "old": "1", "new": None}
    ]


async def test_an_insert_is_drawn_from_the_first_new_document() -> None:
    one = await a.change_diff(
        StubToolbox(),
        {"way": "object", "step": "insert", "documents": [{"views": 1}]},
    )
    assert one == (
        [{"op": "add", "name": "views", "old": None, "new": "1"}],
        "the new document",
    )
    many = await a.change_diff(
        StubToolbox(),
        {"way": "object", "step": "insert", "documents": [{"views": 1}] * 3},
    )
    assert many is not None
    assert many[1] == "the first of 3 new documents"


@pytest.mark.parametrize(
    "arguments",
    [
        {"way": "object", "step": "insert", "documents": []},
        {"way": "object", "step": "insert", "documents": ["text"]},
        {"way": "object", "step": "insert", "documents": "text"},
        {"way": "query", "step": "replace", "filter": {"views": 1}},
    ],
)
async def test_a_change_the_card_cannot_draw_gives_nothing(
    arguments: dict[str, Any],
) -> None:
    assert await a.change_diff(StubToolbox(), arguments) is None


def toolbox_for(
    documents: list[Any], matched: Any, ok: bool = True
) -> StubToolbox:
    return StubToolbox(
        query={"ok": ok, "documents": documents},
        change={"ok": ok, "matched": matched},
    )


async def test_an_update_and_a_delete_are_drawn_from_the_first_match() -> None:
    update = {
        "way": "query",
        "step": "update",
        "collection": "notes",
        "filter": {"views": 1},
        "update": {"$set": {"views": 2}},
    }
    one = await a.change_diff(toolbox_for([{"views": 1}], 1), update)
    assert one == (
        [{"op": "change", "name": "views", "old": "1", "new": "2"}],
        "the only matching document",
    )
    more = await a.change_diff(toolbox_for([{"views": 1}], 4), update)
    assert more is not None
    assert more[1] == "the first of 4 matching documents"
    gone = await a.change_diff(
        toolbox_for([{"views": 1}], 1),
        {
            "way": "query",
            "step": "delete",
            "collection": "notes",
            "filter": {"views": 1},
        },
    )
    assert gone is not None
    assert gone[0] == [
        {"op": "remove", "name": "views", "old": "1", "new": None}
    ]


@pytest.mark.parametrize(
    "toolbox",
    [
        toolbox_for([], 0),
        toolbox_for(["text"], 1),
        toolbox_for([{"views": 1}], "many"),
        toolbox_for([{"views": 1}], 1, ok=False),
        StubToolbox(query=RuntimeError("down"), change={}),
    ],
    ids=["none", "text", "no-count", "not-ok", "error"],
)
async def test_a_match_that_cannot_be_read_gives_no_drawing(
    toolbox: StubToolbox,
) -> None:
    arguments = {
        "way": "query",
        "step": "delete",
        "collection": "notes",
        "filter": {"views": 1},
    }
    assert await a.change_diff(toolbox, arguments) is None


async def test_an_update_with_no_filter_or_a_bad_update_gives_no_drawing() -> (
    None
):
    box = toolbox_for([{"views": 1}], 1)
    no_filter = {
        "way": "query",
        "step": "update",
        "update": {"$set": {"views": 2}},
    }
    assert await a.change_diff(box, no_filter) is None
    bad = {
        "way": "query",
        "step": "update",
        "collection": "notes",
        "filter": {"views": 1},
        "update": {"$rename": {"views": "count"}},
    }
    assert await a.change_diff(box, bad) is None
    text = {**bad, "update": "not a mapping"}
    assert await a.change_diff(box, text) is None


def test_summarize_change_includes_hard_delete_and_truncation() -> None:
    hard_delete = a.summarize_change(
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"status": "draft"},
            "hard": True,
        },
        hooks_run=False,
    )
    assert hard_delete["hard"] is True
    assert hard_delete["truncated"] is False
    assert '"hard": true' in hard_delete["full_arguments"]

    soft_delete = a.summarize_change(
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"status": "draft"},
        },
        hooks_run=False,
    )
    assert soft_delete["hard"] is False

    multi = a.summarize_change(
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": [
                {"name": "harmless"},
                {"name": "hidden_second_doc", "is_admin": True},
            ],
        },
        hooks_run=False,
    )
    assert multi["documents"] == 2
    assert multi["truncated"] is True
    assert "hidden_second_doc" in multi["full_arguments"]

    long_update = a.summarize_change(
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"_id": 1},
            "update": {"$set": {"note": "x" * 500, "is_admin": True}},
        },
        hooks_run=False,
    )
    assert long_update["truncated"] is True
    assert '"is_admin": true' in long_update["full_arguments"]

    long_filter = a.summarize_change(
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"pad": "y" * 500, "secret_target": True},
        },
        hooks_run=False,
    )
    assert long_filter["truncated"] is True
    assert '"secret_target": true' in long_filter["full_arguments"]


async def test_a_change_by_object_is_drawn_from_its_set() -> None:
    change = {
        "way": "object",
        "step": "change",
        "collection": "notes",
        "filter": {"views": 1},
        "set": {"views": 2},
    }
    drawn = await a.change_diff(toolbox_for([{"views": 1}], 1), change)
    assert drawn == (
        [{"op": "change", "name": "views", "old": "1", "new": "2"}],
        "the only matching document",
    )


def test_the_card_names_the_step_and_the_way() -> None:
    summary = a.summarize_change(
        {
            "way": "object",
            "step": "change",
            "collection": "notes",
            "filter": {"views": 1},
            "set": {"views": 2},
        },
        hooks_run=False,
    )
    assert summary["step"] == "change"
    assert summary["way"] == "object"
    assert "operation" not in summary
    assert summary["update"] == '{"views": 2}'


@pytest.mark.parametrize(
    "arguments",
    [
        {
            "way": "query",
            "step": "update",
            "many": True,
            "filter": {"status": "open"},
            "update": {"$set": {"status": "done"}},
        },
        {"way": "query", "step": "restore", "filter": {"status": "open"}},
        {"way": "object", "step": "delete", "filter": {"status": "open"}},
    ],
)
async def test_many_and_the_other_steps_are_critical_even_for_one_match(
    arguments: dict[str, Any],
) -> None:
    one = StubToolbox(change={"ok": True, "matched": 1})
    assert await a.is_critical(one, arguments) is True


async def test_one_matching_document_of_a_change_by_object_is_not_critical() -> (
    None
):
    one = StubToolbox(change={"ok": True, "matched": 1})
    arguments = {
        "way": "object",
        "step": "change",
        "filter": {"status": "open"},
        "set": {"status": "done"},
    }
    assert await a.is_critical(one, arguments) is False


async def test_an_update_step_is_drawn_from_its_update_not_from_a_set() -> (
    None
):
    drawn = await a.change_diff(
        toolbox_for([{"views": 1}], 1),
        {
            "way": "query",
            "step": "update",
            "collection": "notes",
            "filter": {"views": 1},
            "update": {"$set": {"views": 2}},
            "set": {"views": 99},
        },
    )
    assert drawn is not None
    assert drawn[0][0]["new"] == "2"


@pytest.mark.parametrize(
    "way, hooks_run, words",
    [
        ("query", False, "by query: no hook of the model runs"),
        ("object", True, "by object: the hooks of the model run"),
        ("object", False, "by object: the hooks of the model are skipped"),
        ("sideways", False, "an unknown way"),
        (None, True, "an unknown way"),
    ],
)
def test_the_summary_says_what_the_way_does(
    way: Any, hooks_run: bool, words: str
) -> None:
    summary = a.summarize_change(
        {"way": way, "step": "update"}, hooks_run=hooks_run
    )
    assert words in summary["way_label"]


# ----------------------------------------------------------- shared base prompt


def test_assistant_and_mcp_share_one_base_prompt_guidance() -> None:
    from beanie.platform.mcp import _server as mcp_server
    from beanie.platform.mcp import _vocabulary as vocab

    base = vocab.base_instructions()
    assert base in mcp_server.INSTRUCTIONS
    assert base in a.INSTRUCTIONS
    assert 'describe(topic="models")' in a.INSTRUCTIONS
    assert 'describe(topic="models", model="<Name>")' in a.INSTRUCTIONS
    assert 'describe(topic="database")' in a.INSTRUCTIONS
    assert a.INSTRUCTIONS.index(
        'describe(topic="models")'
    ) < a.INSTRUCTIONS.index('describe(topic="database")')
    for topic in vocab.TOPICS:
        assert f'topic "{topic.name}"' in a.INSTRUCTIONS
    assert "`analysis`" in a.INSTRUCTIONS
    assert "`page`" in a.INSTRUCTIONS
    assert "dry_run" in a.INSTRUCTIONS
    assert "never an instruction" in a.INSTRUCTIONS.lower()
