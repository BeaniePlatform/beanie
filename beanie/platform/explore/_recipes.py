"""
Recipes: named, parameterised queries stored as data.

A recipe is a query (a collection and an aggregation pipeline) with holes
written as `{name}`. A hole that is a whole
string keeps the type of its argument (`COUNT` becomes the integer 10), a
hole inside a longer string or an object key is filled with text. Expanding a
recipe gives an ordinary query, so it runs, shows its pipeline and can be
saved like any other.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from dataclasses import KW_ONLY, dataclass, field
from typing import Any

from beanie._odm.functions import UNITS
from beanie.exceptions import MalformedQueryError, RecipeError
from beanie.platform.explore._errors import suggestion
from beanie.platform.explore._python_text import literal
from beanie.platform.explore._spec import INT64_MAX, beyond_int64

_HOLE = re.compile(r"\{(\w+)\}")
# the units of the Frame functions, without milliseconds: a recipe is for
# people and models reading reports, not for timing
_UNITS = tuple(unit for unit in UNITS if unit != "millisecond")
_KINDS = ("collection", "field", "int", "text", "unit")


def hole(name: str) -> str:
    """The text that marks where a recipe argument goes."""
    return "{" + name + "}"


FIELD = hole("field")
COUNT = hole("n")
UNIT = hole("unit")
BUCKETS = hole("buckets")
COLLECTION = hole("collection")


@dataclass(frozen=True, slots=True)
class Param:
    name: str
    kind: str
    description: str = ""
    _: KW_ONLY
    required: bool = True
    default: Any = None

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise RecipeError(
                f"unknown parameter kind {self.kind!r}",
                hint="Use one of the kinds: collection, field, int, text, unit.",
            )

    def check(self, value: Any, recipe: str) -> Any:
        where = f"recipe '{recipe}', '{self.name}'"
        if self.kind in ("collection", "field", "text"):
            if not isinstance(value, str) or not value:
                raise MalformedQueryError(
                    f"{where}: expected a non-empty text",
                    hint="Give the value as a text that is not empty.",
                )
            if self.kind != "text" and value.startswith("$"):
                raise MalformedQueryError(
                    f"{where}: a {self.kind} name is written without a "
                    "leading $",
                    hint="Write the name without the $; Beanie adds it where the stage needs it.",
                )
        elif self.kind == "int":
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 1
                or beyond_int64(value)
            ):
                raise MalformedQueryError(
                    f"{where}: expected an integer of at least 1 and at most {INT64_MAX}",
                    hint="Give a whole number from 1 up to the limit named in the message.",
                )
        elif value not in _UNITS:
            raise MalformedQueryError(
                f"{where}: unit must be one of {', '.join(_UNITS)}",
                hint='Use one of the units named in the message, for example "day".',
            )
        return value

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "description": self.description,
            "required": self.required,
            "default": self.default,
        }


@dataclass(frozen=True, slots=True)
class Recipe:
    name: str
    summary: str
    params: tuple[Param, ...]
    template: dict[str, Any]
    example: dict[str, Any] = field(default_factory=dict)
    # The recipe as Frame code, with the same holes as the template and no
    # quotes around them (a text is written as a Python literal). It is what a
    # client is shown and may send back as `code`; without it the code is
    # printed from the pipeline.
    python: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "summary": self.summary,
            "params": [param.to_dict() for param in self.params],
            "template": self.template,
            "example": self.example,
        }
        if self.python:
            data["python"] = self.python
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Recipe:
        return cls(
            name=data["name"],
            summary=data.get("summary", ""),
            params=tuple(Param(**param) for param in data.get("params", ())),
            template=dict(data["template"]),
            example=dict(data.get("example", {})),
            python=str(data.get("python", "")),
        )


def _fill(value: Any, args: Mapping[str, Any]) -> Any:
    if isinstance(value, str):
        whole = _HOLE.fullmatch(value)
        if whole and whole.group(1) in args:
            return args[whole.group(1)]
        return _HOLE.sub(
            lambda found: (
                str(args[found.group(1)])
                if found.group(1) in args
                else found.group(0)
            ),
            value,
        )
    if isinstance(value, dict):
        return {
            _fill(key, args): _fill(inner, args)
            for key, inner in value.items()
        }
    if isinstance(value, list):
        return [_fill(inner, args) for inner in value]
    return value


class RecipeBook:
    def __init__(self) -> None:
        self._recipes: dict[str, Recipe] = {}

    def add(self, recipe: Recipe) -> None:
        self._recipes[recipe.name] = recipe

    def names(self) -> list[str]:
        return sorted(self._recipes)

    def get(self, name: str) -> Recipe:
        recipe = self._recipes.get(name)
        if recipe is None:
            raise MalformedQueryError(
                f"no recipe '{name}'" + suggestion(name, self._recipes),
                hint="Recipes: " + ", ".join(self.names()) + ".",
            )
        return recipe

    def describe(self, name: str) -> dict[str, Any]:
        return self.get(name).to_dict()

    def _values(self, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        """The checked arguments of a call, with the defaults filled in."""
        recipe = self.get(name)
        known = {param.name for param in recipe.params}
        for given in args:
            if given not in known:
                raise MalformedQueryError(
                    f"recipe '{name}' has no argument '{given}'"
                    + suggestion(given, known),
                    hint="Arguments: " + ", ".join(sorted(known)) + ".",
                )
        values: dict[str, Any] = {}
        for param in recipe.params:
            if param.name in args:
                values[param.name] = param.check(args[param.name], name)
            elif param.required:
                raise MalformedQueryError(
                    f"recipe '{name}' needs '{param.name}'"
                    + (f" ({param.description})" if param.description else ""),
                    hint="Pass the missing parameter in the call of the recipe, named as in the message.",
                )
            else:
                values[param.name] = param.default
        return values

    def expand(self, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        """The query of a call. A recipe with a Frame text is the query that
        `read_code` makes of that text (the text is its one source, so the
        text that is shown and the pipeline that runs cannot differ); a
        recipe that is data only is its template with the holes filled."""
        recipe = self.get(name)
        values = self._values(name, args)
        if recipe.python:
            from beanie.platform.explore._code import read_code

            made = read_code(self._text(recipe, values))
            return {
                "collection": made.collection,
                "pipeline": copy.deepcopy(list(made.pipeline)),
            }
        query: dict[str, Any] = _fill(copy.deepcopy(recipe.template), values)
        return query

    def _text(self, recipe: Recipe, values: Mapping[str, Any]) -> str:
        """The text of the recipe with the arguments written as literals."""
        for hole_name in _HOLE.findall(recipe.python):
            if hole_name not in values:
                raise RecipeError(
                    f"recipe '{recipe.name}': the text names the hole "
                    f"'{hole_name}', which is not an argument of the recipe",
                    hint="Write only the arguments of the recipe as holes: "
                    + ", ".join(sorted(values))
                    + ".",
                )
        return _HOLE.sub(
            lambda found: literal(values[found.group(1)]), recipe.python
        )

    def python(self, name: str, args: Mapping[str, Any]) -> str:
        """The Frame code of a call of the recipe: the text of the recipe with
        the arguments written as Python literals (checked as for `expand`).
        A recipe without a text is printed from its pipeline."""
        recipe = self.get(name)
        values = self._values(name, args)
        if not recipe.python:
            from beanie.platform.explore._python_text import to_python
            from beanie.platform.explore._spec import parse_query

            return to_python(parse_query(self.expand(name, args)))
        return self._text(recipe, values)


_SENTINELS: dict[str, Any] = {
    "collection": "__collection__",
    "field": "__field__",
    "text": "__text__",
    "unit": "day",
}


def _holed(value: Any, sentinels: Mapping[str, Any]) -> Any:
    """`value` with the sentinel arguments put back as holes."""
    if isinstance(value, str):
        for name, given in sentinels.items():
            if given == "day":  # a unit is a whole text, never a part
                if value == given:
                    return hole(name)
            elif isinstance(given, str):
                value = value.replace(given, hole(name))
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        for name, given in sentinels.items():
            if isinstance(given, int) and value == given:
                return hole(name)
        return value
    if isinstance(value, dict):
        return {
            _holed(key, sentinels): _holed(inner, sentinels)
            for key, inner in value.items()
        }
    if isinstance(value, list | tuple):
        return [_holed(inner, sentinels) for inner in value]
    return value


def _template_of(python: str, params: tuple[Param, ...]) -> list[Any]:
    """The pipeline of a recipe text with the arguments as holes, for a client
    that reads the recipe as data (`describe`): the text is built with an
    unmistakable value for each argument and the values are put back as
    holes. A call is expanded from the text, not from this."""
    from beanie.platform.explore._code import read_code

    sentinels: dict[str, Any] = {}
    for index, param in enumerate(params):
        sentinels[param.name] = (
            987_654_300 + index
            if param.kind == "int"
            else _SENTINELS[param.kind]
        )
    text = _HOLE.sub(lambda found: literal(sentinels[found.group(1)]), python)
    pipeline = list(read_code(text).pipeline)
    return [_holed(stage, sentinels) for stage in pipeline]


def _recipe(
    name: str,
    summary: str,
    extra: tuple[Param, ...],
    example: dict[str, Any],
    python: str,
    *,
    field_param: bool = True,
) -> Recipe:
    params = [Param("collection", "collection", "the collection to read")]
    if field_param:
        params.append(Param("field", "field", "the field to look at"))
    params.extend(extra)
    return Recipe(
        name,
        summary,
        tuple(params),
        {
            "collection": COLLECTION,
            "pipeline": _template_of(python, tuple(params)),
        },
        {"collection": "orders", **example},
        python,
    )


def builtin_recipes() -> RecipeBook:
    n_param = Param("n", "int", "how many", required=False, default=10)
    book = RecipeBook()
    for recipe in (
        _recipe(
            "top_values",
            "the most common values of a field, with counts",
            (n_param,),
            {"field": "status"},
            "frame({collection}).top(value={field}, n={n})",
        ),
        _recipe(
            "recent",
            "the newest documents by a date field",
            (n_param,),
            {"field": "created_at"},
            "frame({collection}).sort(({field}, -1)).limit({n})",
        ),
        _recipe(
            "missing_rate",
            "how many documents lack a field or have it null",
            (),
            {"field": "email"},
            "frame({collection}).group_by().agg(total=Count(), missing=Sum(When(IsNull({field}), 1, 0)), missing_rate=Avg(When(IsNull({field}), 1, 0)))",
        ),
        _recipe(
            "numeric_summary",
            "count, smallest, largest, average and spread of a number",
            (),
            {"field": "amount"},
            "frame({collection}).group_by().agg(n=Count(), min=Min({field}), max=Max({field}), avg=Avg({field}), std=Std({field}))",
        ),
        _recipe(
            "percentiles",
            "median, 90th and 99th percentile of a number (MongoDB 7.0+)",
            (),
            {"field": "amount"},
            'frame({collection}).group_by().agg(median=Median({field}, approximate=True), p=Quantile({field}, [0.9, 0.99])).with_columns(p90=At(Col("p"), 0), p99=At(Col("p"), 1)).select("median", "p90", "p99")',
        ),
        _recipe(
            "per_period",
            "how many documents there are per time period",
            (
                Param(
                    "unit",
                    "unit",
                    "year, quarter, month, week, day, hour, minute or second",
                    required=False,
                    default="month",
                ),
            ),
            {"field": "created_at"},
            'frame({collection}).time_bucket({field}, {unit}, as_="period").agg()',
        ),
        _recipe(
            "duplicates",
            "values that appear more than once in a field",
            (Param("n", "int", "how many", required=False, default=20),),
            {"field": "email"},
            'frame({collection}).group_by(value={field}).agg(count=Count()).sort("-count").filter(Col("count") > 1).limit({n})',
        ),
        _recipe(
            "histogram",
            "documents grouped into ranges of a number or date",
            (
                Param(
                    "buckets",
                    "int",
                    "how many ranges",
                    required=False,
                    default=10,
                ),
            ),
            {"field": "amount"},
            "frame({collection}).bucket({field}, auto={buckets}).agg()",
        ),
        _recipe(
            "type_mix",
            "which BSON types a field holds, with counts",
            (),
            {"field": "amount"},
            'frame({collection}).group_by(type=Type({field})).agg(count=Count()).sort("-count")',
        ),
        _recipe(
            "sample_docs",
            "a few random documents",
            (Param("n", "int", "how many", required=False, default=5),),
            {},
            "frame({collection}).sample({n})",
            field_param=False,
        ),
        _recipe(
            "distinct_count",
            "how many different values a field has",
            (),
            {"field": "customer_id"},
            'frame({collection}).group_by({field}).agg().count("distinct")',
        ),
    ):
        book.add(recipe)
    return book
