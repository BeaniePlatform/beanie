"""BEANI-1903: the examples of docs/odm/call-forms.md are run. The page marks
its code with `python models` (defined once) and `python run` (an example,
run with top level `await` in a new database)."""

import ast
import re
import types

import pytest

from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "call-forms.md"
FENCE = re.compile(r"^```python (models|run)\n(.*?)^```", re.M | re.S)
TEXT = PAGE.read_text(encoding="utf8")
MODELS = "".join(
    m.group(2) for m in FENCE.finditer(TEXT) if m.group(1) == "models"
)
RUNS = [m.group(2) for m in FENCE.finditer(TEXT) if m.group(1) == "run"]


def test_the_page_has_examples():
    assert MODELS
    assert len(RUNS) >= 4


@pytest.mark.parametrize(
    "code", RUNS, ids=[f"example{n}" for n in range(len(RUNS))]
)
async def test_an_example_of_the_page_runs(fresh, code):
    scope = types.ModuleType("call_forms_page").__dict__
    exec(MODELS, scope)
    await fresh(scope["Note"])
    compiled = compile(
        code, "call-forms.md", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
    )
    result = eval(compiled, scope)
    if result is not None:
        await result
