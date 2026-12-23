"""Which index of the database stands in the way of a declared one
(docs/odm/indexes.md "What happens at start"): one public function of the
module of the index descriptions says it."""

import pytest
from pymongo import IndexModel

from beanie._odm.fields import indexed

pytestmark = pytest.mark.unit

SERVER_ENTRY = {"key": [("a", 1)], "unique": True}


@pytest.mark.parametrize(
    "name, entry, blocks, matches",
    [
        ("a_1", SERVER_ENTRY, True, True),
        ("a_1", {"key": [("a", 1)]}, True, False),
        ("a_1", {"key": [("z", 1)]}, True, False),
        ("by_hand", SERVER_ENTRY, True, False),
        ("by_hand", {"key": [("a", -1)]}, False, False),
        ("by_hand", {"key": [("z", 1)]}, False, False),
    ],
    ids=[
        "the same index",
        "the same name, other options",
        "the same name, other key",
        "the same key, another name",
        "another direction, another name",
        "another key, another name",
    ],
)
def test_one_function_says_what_stands_in_the_way_of_a_declared_index(
    name, entry, blocks, matches
):
    document = IndexModel("a", unique=True).document

    assert indexed.server_index_blocks(document, name, entry) is blocks
    assert indexed.server_index_matches(document, name, entry) is matches


@pytest.mark.parametrize(
    "server_options",
    [
        {"expireAfterSeconds": 3600},
        {"expireAfterSeconds": 0},
        {"unique": True},
        {"sparse": True},
        {"hidden": True},
        {"partialFilterExpression": {"active": True}},
        {"collation": {"locale": "en", "strength": 2}},
    ],
    ids=[
        "ttl_seconds",
        "ttl_zero",
        "unique",
        "sparse",
        "hidden",
        "partial_filter",
        "collation",
    ],
)
def test_server_index_matches_rejects_removed_behavior_options(server_options):
    document = IndexModel("seen").document
    entry = {"key": [("seen", 1)], "v": 2, **server_options}

    assert indexed.server_index_matches(document, "seen_1", entry) is False


def test_server_index_matches_rejects_removed_wildcard_projection():
    document = IndexModel([("$**", 1)], name="all_fields").document
    entry = {
        "key": [("$**", 1)],
        "v": 2,
        "wildcardProjection": {"meta": 1},
    }

    assert indexed.server_index_matches(document, "all_fields", entry) is False
