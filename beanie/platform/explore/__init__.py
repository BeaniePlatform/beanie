"""
Queries for exploring data: a collection and an aggregation pipeline.

A query is plain MongoDB (`{"collection": "orders", "pipeline": [...]}`). It
runs through the data service, so the policy and the gate in front of the
database apply to it.

Experimental API: names here may change in a minor release.
"""

from beanie.platform.explore._code import Limits, read_code
from beanie.platform.explore._cost import Cost, Plan, assess, parse_explain
from beanie.platform.explore._errors import suggestion
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._recipes import (
    Param,
    Recipe,
    RecipeBook,
    builtin_recipes,
)
from beanie.platform.explore._spec import Query, parse_query
from beanie.platform.explore._store import QueryStore

__all__ = [
    "Cost",
    "Limits",
    "Param",
    "Plan",
    "Query",
    "QueryStore",
    "Recipe",
    "RecipeBook",
    "assess",
    "builtin_recipes",
    "parse_explain",
    "parse_query",
    "read_code",
    "suggestion",
    "to_python",
]


def _publish() -> None:
    # The names of this package are defined in its private submodules; they count
    # as public by the package path (as in beanie.queue and
    # beanie.platform.mcp), so `__module__` is the package.
    namespace = globals()
    for name in __all__:
        namespace[name].__module__ = __name__


_publish()
del _publish
