"""
Atlas Search operators for ``FindMany.search(...)``.

Kept as a separate namespace (like `beanie.agg`) because `beanie.operators`
already has a `Text` operator for the `$text` query operator. Every operator
compiles to the dict that goes under the `$search` stage; a raw dict is
accepted anywhere an operator is.

```python
from beanie import search

await Article.search(
    search.Compound(
        must=[search.SearchText("cat", path=Article.title)],
        must_not=[search.SearchText("dog", path=Article.title)],
    )
).to_list()
```
"""

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from beanie.exceptions import QueryError

# A field name, a document field (`Article.title`, a `str`) or a list of
# them.
SearchPath = str | Sequence[str]


def _path(path: Any) -> Any:
    """An Atlas path is a name, an object (`{"wildcard": "*"}`, `{"value":
    "title", "multi": "english"}`) or a list of them: an object is kept as it
    is."""
    if isinstance(path, Mapping):
        return dict(path)
    if isinstance(path, (list, tuple)):
        return [_path(item) for item in path]
    return str(path)


def _check_text(what: str, value: Any, hint: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise QueryError(
            f"{what} must be a non-empty text, got {value!r}", hint=hint
        )


def _check_query(query: Any) -> None:
    hint = "Give the text to search for, or a list of texts."
    if isinstance(query, str):
        _check_text("a search query", query, hint)
    elif isinstance(query, Sequence) and query:
        for item in query:
            _check_text("a search query", item, hint)
    else:
        raise QueryError(
            f"a search query is a text or a list of texts, got {query!r}",
            hint=hint,
        )


def _check_path(path: Any) -> None:
    hint = 'Name the field to search, for example path="title" or path=Article.title.'
    if isinstance(path, (list, tuple)):
        if not path:
            raise QueryError("the search path is an empty list", hint=hint)
        items = path
    else:
        items = [path]
    for item in items:
        if isinstance(item, Mapping):
            if not item:
                raise QueryError(
                    "the search path is an empty object", hint=hint
                )
            continue
        if item is None or not str(item).strip():
            raise QueryError(
                f"the search path has an empty name: {item!r}", hint=hint
            )


FUZZY_OPTIONS = {
    "maxEdits": (1, 2),
    "prefixLength": None,
    "maxExpansions": None,
}


def _check_fuzzy(fuzzy: Any) -> None:
    hint = 'Write fuzzy as a dict, for example {"maxEdits": 1}; the keys are maxEdits (1 or 2), prefixLength and maxExpansions.'
    if fuzzy is None:
        return
    if not isinstance(fuzzy, Mapping):
        raise QueryError(f"fuzzy is a dict, got {fuzzy!r}", hint=hint)
    for key, value in fuzzy.items():
        if key not in FUZZY_OPTIONS:
            raise QueryError(f"fuzzy has no option {key!r}", hint=hint)
        allowed = FUZZY_OPTIONS[key]
        whole = isinstance(value, int) and not isinstance(value, bool)
        if not whole or (allowed is not None and value not in allowed):
            raise QueryError(
                f"the fuzzy option {key!r} cannot be {value!r}", hint=hint
            )
        if value < 0:
            raise QueryError(
                f"the fuzzy option {key!r} cannot be negative", hint=hint
            )


class SearchOperator(ABC):
    """Base class for `$search` operators."""

    @abstractmethod
    def compile(self) -> dict[str, Any]: ...


Clause = SearchOperator | Mapping[str, Any]


def _compile(clause: Clause) -> dict[str, Any]:
    if isinstance(clause, SearchOperator):
        return clause.compile()
    return dict(clause)


class _QueryOperator(SearchOperator):
    """An operator that matches a query in a path: `SearchText`, `Phrase` and
    `Autocomplete` compile to `{name: {"query": ..., "path": ..., ...}}`
    and differ in the name and in one option."""

    name: ClassVar[str]

    def __init__(
        self, query: str | Sequence[str], *, path: SearchPath
    ) -> None:
        _check_query(query)
        _check_path(path)
        self.query = query
        self.path = path

    def _options(self) -> dict[str, Any]:
        return {}

    def compile(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "query": self.query,
            "path": _path(self.path),
            **self._options(),
        }
        return {self.name: body}


class _FuzzyOperator(_QueryOperator):
    def __init__(
        self,
        query: str | Sequence[str],
        *,
        path: SearchPath,
        fuzzy: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(query, path=path)
        _check_fuzzy(fuzzy)
        self.fuzzy = fuzzy

    def _options(self) -> dict[str, Any]:
        if self.fuzzy is None:
            return {}
        return {"fuzzy": dict(self.fuzzy)}


class SearchText(_FuzzyOperator):
    """`{"text": {"query": ..., "path": ...}}` - analyzed full-text match."""

    name = "text"


class Phrase(_QueryOperator):
    """`{"phrase": ...}` - terms in order, optionally `slop` apart."""

    name = "phrase"

    def __init__(
        self,
        query: str | Sequence[str],
        *,
        path: SearchPath,
        slop: int | None = None,
    ) -> None:
        super().__init__(query, path=path)
        if slop is not None and (
            isinstance(slop, bool) or not isinstance(slop, int) or slop < 0
        ):
            raise QueryError(
                f"slop is a whole number from 0, got {slop!r}",
                hint="Write slop=0 for terms side by side, slop=2 for up to two words between.",
            )
        self.slop = slop

    def _options(self) -> dict[str, Any]:
        if self.slop is None:
            return {}
        return {"slop": self.slop}


class Autocomplete(_FuzzyOperator):
    """`{"autocomplete": ...}` - needs an autocomplete field mapping."""

    name = "autocomplete"


class Compound(SearchOperator):
    """
    `{"compound": ...}` - combine clauses: `must` and `should` contribute to
    the score, `filter` and `must_not` do not.
    """

    def __init__(
        self,
        *,
        must: Sequence[Clause] = (),
        should: Sequence[Clause] = (),
        filters: Sequence[Clause] = (),
        must_not: Sequence[Clause] = (),
        minimum_should_match: int | None = None,
    ) -> None:
        groups = (
            ("must", must),
            ("should", should),
            ("filters", filters),
            ("must_not", must_not),
        )
        hint = "Give each group as a list of operators (search.SearchText(...)) or dicts."
        for name, clauses in groups:
            if isinstance(clauses, (str, bytes, Mapping)) or not isinstance(
                clauses, Sequence
            ):
                raise QueryError(
                    f"{name} is a list of clauses, got {clauses!r}",
                    hint=hint,
                )
            for clause in clauses:
                if not isinstance(clause, (SearchOperator, Mapping)):
                    raise QueryError(
                        f"a clause of {name} is an operator or a dict, got "
                        f"{clause!r}",
                        hint=hint,
                    )
        if minimum_should_match is not None and (
            isinstance(minimum_should_match, bool)
            or not isinstance(minimum_should_match, int)
            or minimum_should_match < 0
        ):
            raise QueryError(
                f"minimum_should_match is a whole number from 0, got "
                f"{minimum_should_match!r}",
                hint="Write, for example, minimum_should_match=1.",
            )
        if not any((must, should, filters, must_not)):
            raise QueryError(
                "a compound needs at least one clause, it has none",
                hint="Give at least one of must, should, filters and "
                "must_not, for example Compound(must=[SearchText(...)]).",
            )
        self.must = must
        self.should = should
        self.filters = filters
        self.must_not = must_not
        self.minimum_should_match = minimum_should_match

    def compile(self) -> dict[str, Any]:
        body: dict[str, Any] = {}
        for key, clauses in (
            ("must", self.must),
            ("should", self.should),
            ("filter", self.filters),
            ("mustNot", self.must_not),
        ):
            if clauses:
                body[key] = [_compile(clause) for clause in clauses]
        if self.minimum_should_match is not None:
            body["minimumShouldMatch"] = self.minimum_should_match
        return {"compound": body}


__all__ = [
    "Autocomplete",
    "Compound",
    "Phrase",
    "SearchOperator",
    "SearchText",
]
