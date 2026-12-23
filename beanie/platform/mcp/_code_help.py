"""
The help page for code: `describe` with topic "code".

Models that write Beanie or Frame code need to know what the reader accepts.
The names (steps, functions, operators) come from the reader itself, so a
step that is added there appears here without editing a list. Only the
grouping and the examples are written by hand, and a test reads every example
with the reader, so an example cannot go stale either. A step that no group
names lands in the group "other".
"""

from __future__ import annotations

import inspect
from typing import Any

from beanie._odm.queries.frame import Frame
from beanie.platform.explore._code import vocabulary

# group name, steps in the group, examples (one per line)
GROUPS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "filter",
        (
            "filter",
            "drop_nulls",
            "fill_null",
            "unique",
            "distinct",
            "sample",
            "limit",
            "skip",
            "top",
            "count",
        ),
        (
            'frame("orders").filter(col("amount") > 10).limit(20)',
            'frame("orders").filter({"plan": "pro"}).count()',
            'frame("orders").top("plan", n=3)',
            'frame("orders").filter((col("amount") > 10) & (col("plan") == "pro"))',
            'frame("orders").filter(~((col("a") > 1) | (col("b") < 5)))',
        ),
    ),
    (
        "shape",
        (
            "select",
            "with_columns",
            "rename",
            "drop",
            "explode",
            "unpivot",
            "pivot",
        ),
        (
            'frame("orders").with_columns(double=col("amount") * 2)'
            '.select("customer", "double")',
            'frame("orders").rename(amount="price")',
        ),
    ),
    (
        "group",
        ("group_by", "time_bucket", "bucket", "facet", "describe"),
        (
            'frame("orders").group_by("plan").agg(revenue=Sum("amount"))'
            '.sort("-revenue")',
            'frame("orders").time_bucket("placed", "month")'
            '.agg(n=Count(), total=Sum("amount"))',
            'frame("tickets").group_by("agent").agg(high=Sum(When('
            'col("priority") == "high", 1, 0)))',
            'frame("orders").group_by(lines=agg.Size("items")).agg(n=Count())',
            'frame("orders").group_by().agg(n=Count(), total=Sum("amount"))',
        ),
    ),
    (
        "join",
        ("lookup", "join", "concat", "union"),
        (
            'frame("orders").join(frame("customers"), left_on="customer", '
            'right_on="name")',
        ),
    ),
    (
        "order and fill",
        ("sort", "forward_fill", "backward_fill", "densify"),
        (
            'frame("orders").sort("-amount").limit(5)',
            'frame("prices").forward_fill("price", sort="day", '
            'partition_by="ticker")',
        ),
    ),
    (
        "window",
        (),
        (
            'frame("orders").with_columns(avg7=Avg("total")'
            '.over(sort="placed", window=Range(-7, 0, unit="day")))',
            'frame("products").with_columns('
            "share=col('price') / Sum('price').over(window='all'))",
        ),
    ),
)

WINDOWS = (
    "A column over a window is Sum(...), Avg(...) and the like with "
    ".over(partition_by, sort, window). window is 'running', 'all', a number "
    "of rows, a pair like (-2, 0), Rows(low, high) or Range(low, high, "
    "unit='day'). Range goes by the value of the sort field (a date or a "
    "number, not an id); Rank(), DenseRank(), RowNumber() and Shift(field) "
    "take only sort and partition_by, and so does ExpMovingAvg(field, "
    "alpha=0.3) or ExpMovingAvg(field, n=10)."
)

REFUSED = (
    "imports, names that start with an underscore, loops, comprehensions, "
    "f-strings, raw_stage, anything not listed here."
)

WHAT = (
    "Beanie or Frame code in 'code' is one more way to ask a query, next to "
    "a MongoDB pipeline. It is code as text, read and never run; it gives "
    "the same pipeline the code gives on your machine and the answer shows "
    "that pipeline. Start from a model that describe() lists, or from "
    'frame("collection"), then chain the steps. It is short where MQL is '
    "long (explode, time_bucket, pivot, unpivot, window columns, fill and "
    "densify) and it knows the Beanie models you were given. A MongoDB "
    "pipeline (collection and pipeline) stays the default: use it for a "
    "stage the code has no step for, or when you already hold the pipeline."
)


MISTAKES = (
    "There is no CountIf: count by a condition with Sum(When(cond, 1, 0)). "
    "There is no Quarter: use Ceil(Month(field) / 3).",
    "agg(...) comes after group_by, time_bucket or bucket. Totals over all "
    "rows are group_by().agg(...). count() alone gives the number of rows.",
    "Size(field, n) is the filter operator. The length of an array is "
    "agg.Size('items'); write agg.Name when a name is on both lists.",
    "Comparisons joined with & | ~ need parentheses around each one: "
    "(col('a') > 1) & (col('b') < 5). Without them Python reads a > (1 & b) "
    "and the reader refuses with a hint.",
    "One row per array element is explode('items'), there is no unwind.",
    "Count() takes no argument: Count() counts rows, CountDistinct(f) counts "
    "different values.",
    "join and lookup need left_on; how is 'inner' or 'left', nothing else. "
    "To find rows without a match use a pipeline ($lookup, then $match "
    "with $size 0).",
    "A window (Sum(...).over(...)) may be part of arithmetic, a "
    "comparison or a function in with_columns, select and filter: "
    "col('price') / Sum('price').over(window='all'). A window inside "
    "another window is refused.",
    "time_bucket names its column 'bucket' (as_='month' renames it), the "
    "original date field is gone after it: sort by that name.",
)


MODELS_NOTE = (
    "When describe() lists 'models', use them by name: Frame(Orders) or "
    "Orders.find(...).frame(). A model that has links opens them by itself, "
    "so a field of the linked document is a path: "
    "Frame(Orders).filter(col('customer.name') == 'ann'). Without models "
    'start from frame("collection"), and join with the steps join and '
    "lookup; a pipeline with $lookup does the same."
)


def signature_text(name: str) -> str:
    """name(args) as a call is written: names and defaults, no types."""
    method = getattr(Frame, name, None)
    if method is None:
        return f"{name}(...)"
    parts: list[str] = []
    star = False
    for param in inspect.signature(method).parameters.values():
        if param.name == "self":
            continue
        if param.kind is param.VAR_POSITIONAL:
            parts.append(f"*{param.name}")
            star = True
            continue
        if param.kind is param.VAR_KEYWORD:
            parts.append(f"**{param.name}")
            continue
        if param.kind is param.KEYWORD_ONLY and not star:
            parts.append("*")
            star = True
        default = "" if param.default is param.empty else f"={param.default!r}"
        parts.append(f"{param.name}{default}")
    return f"{name}({', '.join(parts)})"


def code_page() -> dict[str, Any]:
    names = vocabulary()
    listed = {step for _, steps, _ in GROUPS for step in steps}
    groups = [
        {"name": name, "steps": list(steps), "examples": list(examples)}
        for name, steps, examples in GROUPS
    ]
    other = [step for step in names.steps if step not in listed]
    if other:
        groups.append({"name": "other", "steps": other, "examples": []})
    return {
        "what": WHAT,
        "models": MODELS_NOTE,
        "groups": groups,
        "signatures": {name: signature_text(name) for name in names.steps},
        "mistakes": list(MISTAKES),
        "clashes": {
            name: f"{name} alone is the filter operator, agg.{name} is "
            "the expression"
            for name in sorted(set(names.functions) & set(names.operators))
        },
        "col": 'col("path.to.field") names a field; comparisons and '
        "arithmetic of fields work: col('a') > 1, col('a') * col('b').",
        "functions": list(names.functions),
        "operators": list(names.operators),
        "windows": WINDOWS,
        "refused": REFUSED,
    }


def code_summary() -> dict[str, str]:
    """The short form that the query topic carries."""
    names = vocabulary()
    return {
        "what": WHAT,
        "example": GROUPS[2][2][0],
        "allowed": "frame(collection) or a model, the Frame steps ("
        + ", ".join(names.steps)
        + "), col(path) for a field, the accumulators and expression "
        "functions of agg ("
        + ", ".join(names.functions)
        + "), the filter operators ("
        + ", ".join(names.operators)
        + "), comparisons and arithmetic of fields, text, numbers, lists "
        "and objects.",
        "windows": WINDOWS,
        "windows_example": GROUPS[5][2][0],
        "refused": REFUSED,
        "more": "describe topic 'code'",
    }
