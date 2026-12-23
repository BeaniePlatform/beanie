"""The write verbs of a find query take their settings (session, bulk_writer,
hard) only by name; only the data go by position."""

import inspect

import pytest

from beanie.queries import FindMany, FindOne

pytestmark = pytest.mark.unit

POSITIONAL = (
    inspect.Parameter.POSITIONAL_ONLY,
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
)

# (class, verb) -> the data that may go by position
VERBS = {
    (FindOne, "delete_one"): [],
    (FindOne, "replace_one"): ["document"],
    (FindMany, "delete_many"): [],
}


@pytest.mark.parametrize(
    "owner,verb", sorted(VERBS, key=lambda k: (k[0].__name__, k[1]))
)
def test_only_the_data_of_a_query_verb_go_by_position(owner, verb):
    parameters = inspect.signature(getattr(owner, verb)).parameters
    positional = [
        name
        for name, parameter in parameters.items()
        if parameter.kind in POSITIONAL and name != "self"
    ]
    assert positional == VERBS[owner, verb]
