"""BEANI-2367 F11: the ODM runs the hooks of a write in one place,
`run_hooks` of `beanie/_odm/actions.py`. No other module calls
`ActionRegistry.run_actions` (the migration of a batch included), and only
the modules that need the list of hooks itself read it with
`ActionRegistry.get_action_list`: the cascade does not ask first whether a
class has hooks, because the runner of the hooks does that already.

The scan reads the code of the whole package `beanie/` with `ast`."""

import ast

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"

# (name called on ActionRegistry) -> the files under beanie/ that may call it
ALLOWED = {
    "run_actions": {"_odm/actions.py"},
    "get_action_list": {
        "_odm/actions.py",
        "_odm/utils/init/class_setup.py",
        "_odm/write_call.py",
    },
}


def calls_on_the_registry(source: str) -> list[tuple[str, int]]:
    """(name, line) of each `ActionRegistry.<name>(...)` call."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "ActionRegistry"
        ):
            found.append((node.func.attr, node.lineno))
    return sorted(found, key=lambda item: item[1])


def test_the_scan_finds_a_call_on_the_registry():
    source = (
        "async def one(document):\n"
        "    await ActionRegistry.run_actions(document, e, d, [])\n"
        "    ActionRegistry.get_action_list(type(document), e, d)\n"
        "    other.run_actions(document)\n"
    )
    assert calls_on_the_registry(source) == [
        ("run_actions", 2),
        ("get_action_list", 3),
    ]


def test_the_registry_is_called_only_where_the_hooks_are_run_or_listed():
    outside: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        for name, line in calls_on_the_registry(path.read_text()):
            if name in ALLOWED and relative not in ALLOWED[name]:
                outside.append(
                    f"beanie/{relative}:{line} ActionRegistry.{name}"
                )
    assert outside == []
