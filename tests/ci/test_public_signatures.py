"""BEANI-1879 (decision 71 A of Roman): the signature of the public API is part
of the semver promise of 3.x.

public_signatures.json lies next to public_surface.json. For every public name
of a public module it holds the kind (class, function, async function, ...) and
`inspect.signature`, and for a class the same for each public member that is
defined in beanie (a member inherited from another public class is listed
there, not here). A name that a public module only re-exports from another
public module is one line "same as <module>.<name>".

A change of a signature fails this test until the file is updated on purpose
and BEANI-252 has a BREAKING or DEPRECATED row. To update the file after a
decision:
    BEANIE_UPDATE_SURFACE=1 python -m pytest tests/ci/test_public_signatures.py
"""

import enum
import importlib
import inspect
import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from tests.support.process import REPOSITORY, run_python

HERE = Path(__file__).parent
ROOT = REPOSITORY
SIGNATURES = HERE / "public_signatures.json"


def _is_old_module(name: str) -> bool:
    """An old Beanie 2 module (its file calls warn_old_module) only
    re-exports: its names are described where they live."""
    path = ROOT.joinpath(*name.split("."))
    path = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    return "warn_old_module(" in path.read_text("utf-8")


SURFACE = {
    module: names
    for module, names in json.loads(
        (HERE / "public_surface.json").read_text("utf-8")
    ).items()
    if not _is_old_module(module)
}


def _normalize_typing_repr(text: str) -> str:
    """Normalize typing repr differences across Python 3.11-3.15 so the
    signature snapshot is identical on every supported interpreter:
    Python 3.14 formats `Union[A, B]` as `A | B`, `Optional[A]` as `A | None`,
    `typing.Any` as `Any`, and `typing.Annotated[...]` as `Annotated[...]`.
    Python 3.13 exposes `pathlib.Path` as `pathlib._local.Path`.
    """
    text = (
        text.replace("pathlib._local.", "pathlib.")
        .replace("typing.Any", "Any")
        .replace("typing.Annotated[", "Annotated[")
        .replace("typing.Union[", "Union[")
        .replace("typing.Optional[", "Optional[")
    )
    for prefix in ("Union[", "Optional["):
        while True:
            idx = text.find(prefix)
            if idx == -1:
                break
            depth = 0
            parts: list[str] = []
            cur: list[str] = []
            end = -1
            for pos in range(idx + len(prefix), len(text)):
                ch = text[pos]
                if ch in "[({":
                    depth += 1
                    cur.append(ch)
                elif ch in "])}":
                    if depth == 0 and ch == "]":
                        parts.append("".join(cur).strip())
                        end = pos
                        break
                    depth -= 1
                    cur.append(ch)
                elif ch == "," and depth == 0:
                    parts.append("".join(cur).strip())
                    cur = []
                else:
                    cur.append(ch)
            if end == -1:
                break
            parts = ["None" if p == "NoneType" else p for p in parts]
            if prefix == "Optional[":
                parts.append("None")
            text = text[:idx] + " | ".join(parts) + text[end + 1 :]
    return text


def _signature(obj: Any) -> str:
    try:
        text = str(inspect.signature(obj))
    except (TypeError, ValueError):
        return "(?)"
    # a default that is an object prints its address, which changes per run
    text = re.sub(r" at 0x[0-9a-f]+>", ">", text)
    return _normalize_typing_repr(text)


def _kind(obj: Any) -> str:
    if isinstance(obj, type):
        return "enum" if issubclass(obj, enum.Enum) else "class"
    if inspect.iscoroutinefunction(obj):
        return "async function"
    return "function" if callable(obj) else "value"


def _own(obj: Any, module: str) -> bool:
    return getattr(obj, "__module__", None) == module


def _member(owner: type, name: str) -> dict[str, str] | None:
    raw = inspect.getattr_static(owner, name)
    if isinstance(raw, property):
        described = {
            "kind": "property",
            "settable": "yes" if raw.fset is not None else "no",
        }
        if getattr(raw, "__isabstractmethod__", False):
            described["abstract"] = "yes"
        return described
    if isinstance(raw, classmethod):
        func = raw.__func__
        kind = (
            "async classmethod"
            if inspect.iscoroutinefunction(func)
            else "classmethod"
        )
        described = {
            "kind": kind,
            "signature": _signature(getattr(owner, name)),
        }
        if getattr(func, "__isabstractmethod__", False):
            described["abstract"] = "yes"
        return described
    if isinstance(raw, staticmethod):
        func = raw.__func__
        kind = (
            "async staticmethod"
            if inspect.iscoroutinefunction(func)
            else "staticmethod"
        )
        described = {"kind": kind, "signature": _signature(func)}
        if getattr(func, "__isabstractmethod__", False):
            described["abstract"] = "yes"
        return described
    if inspect.isfunction(raw):
        kind = "async method" if inspect.iscoroutinefunction(raw) else "method"
        described = {"kind": kind, "signature": _signature(raw)}
        if getattr(raw, "__isabstractmethod__", False):
            described["abstract"] = "yes"
        return described
    if isinstance(raw, type):
        return {"kind": "nested class"}
    if not callable(raw):
        # a constant or a default of the class: its type is the promise
        name = type(raw).__name__
        if name == "member_descriptor" or name.startswith("_"):
            # a slot, a field of a named tuple or a pydantic descriptor: a
            # name that the interpreter or pydantic gives, not Beanie
            return {"kind": "slot"}
        return {"kind": "attribute", "type": name}
    return None


def _members(cls: type, public_classes: set[type]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if issubclass(cls, enum.Enum):
        for name, member in cls.__members__.items():
            result[name] = {"kind": "member", "value": repr(member.value)}
    for name in sorted(dir(cls)):
        if name.startswith("_") or name in result:
            continue
        definer = next(
            (base for base in cls.__mro__ if name in vars(base)), None
        )
        if definer is None or not (definer.__module__ or "").startswith(
            "beanie"
        ):
            continue
        if definer is not cls and definer in public_classes:
            continue
        described = _member(definer, name)
        if described is not None:
            result[name] = described
    return result


NOT_IMPORTED: set[str] = set()


def _import(module: str) -> Any:
    """The module, or None: a module of an optional extra that is not
    installed is left out of the comparison (as in test_public_surface), and
    the snapshot is never rewritten from a run that left one out."""
    try:
        return importlib.import_module(module)
    except ImportError:
        NOT_IMPORTED.add(module)
        return None


def _public_classes() -> set[type]:
    found: set[type] = set()
    for module, names in SURFACE.items():
        if not names:
            continue
        imported = _import(module)
        if imported is None:
            continue
        for name in names:
            value = getattr(imported, name, None)
            if isinstance(value, type):
                found.add(value)
    return found


def _current() -> dict[str, Any]:
    public_classes = _public_classes()
    homes: dict[int, str] = {}
    snapshot: dict[str, Any] = {}
    for module, names in sorted(SURFACE.items()):
        if not names:
            continue
        imported = _import(module)
        if imported is None:
            continue
        for name in sorted(names):
            value = getattr(imported, name, None)
            if value is None:
                continue
            key = f"{module}.{name}"
            home = homes.setdefault(id(value), key)
            if home != key:
                snapshot[key] = {"kind": "same as", "target": home}
                continue
            entry: dict[str, Any] = {"kind": _kind(value)}
            if isinstance(value, type):
                entry["signature"] = _signature(value)
                entry["members"] = _members(value, public_classes)
            elif callable(value):
                entry["signature"] = _signature(value)
            snapshot[key] = entry
    return snapshot


def differences(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """What changed between two snapshots, one line each, with the old and
    the new signature."""
    lines: list[str] = []
    for key in sorted(set(old) | set(new)):
        before, after = old.get(key), new.get(key)
        if before is None:
            lines.append(f"new public name {key}")
        elif after is None:
            lines.append(f"public name gone: {key}")
        elif before != after:
            lines.extend(_entry_differences(key, before, after))
    return lines


def _entry_differences(
    key: str, before: dict[str, Any], after: dict[str, Any]
) -> list[str]:
    lines: list[str] = []
    for field in ("kind", "signature", "target"):
        if before.get(field) != after.get(field):
            lines.append(
                f"{key}: {field} was {before.get(field)!r}, now "
                f"{after.get(field)!r}"
            )
    old_members, new_members = (
        before.get("members", {}),
        after.get("members", {}),
    )
    for name in sorted(set(old_members) | set(new_members)):
        old_m, new_m = old_members.get(name), new_members.get(name)
        if old_m is None:
            lines.append(f"{key}.{name}: new public member {new_m}")
        elif new_m is None:
            lines.append(f"{key}.{name}: public member gone (was {old_m})")
        elif old_m != new_m:
            lines.append(f"{key}.{name}: was {old_m}, now {new_m}")
    return lines


def _current_in_a_clean_process() -> dict[str, Any]:
    """The snapshot as a fresh interpreter sees it. After `init_beanie` a
    model class has other members and another signature (the aliases of its
    fields, the references of its fields), so a run that came after a test
    that initialised a model would differ from one that did not."""
    code = (
        "import json;"
        "from tests.ci import test_public_signatures as t;"
        "print('SNAPSHOT=' + json.dumps({'snapshot': t._current(),"
        " 'skipped': sorted(t.NOT_IMPORTED)}))"
    )
    done = run_python(
        code,
        cwd=REPOSITORY,
        env={**os.environ, "PYTHONWARNINGS": "ignore"},
        isolated=False,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(
        row
        for row in reversed(done.stdout.splitlines())
        if row.startswith("SNAPSHOT=")
    )
    answer = json.loads(line.removeprefix("SNAPSHOT="))
    NOT_IMPORTED.update(answer["skipped"])
    return answer["snapshot"]


def _normalize_entry(entry: dict[str, Any]) -> dict[str, Any]:
    out = dict(entry)
    if isinstance(out.get("signature"), str):
        out["signature"] = _normalize_typing_repr(out["signature"])
    if isinstance(out.get("members"), dict):
        out["members"] = {
            name: (
                {**member, "signature": _normalize_typing_repr(member["signature"])}
                if isinstance(member, dict)
                and isinstance(member.get("signature"), str)
                else member
            )
            for name, member in out["members"].items()
        }
    return out


def _changes(current: dict[str, Any] | None = None) -> list[str]:
    if current is None:
        current = _current_in_a_clean_process()
    expected = json.loads(SIGNATURES.read_text("utf-8"))
    expected = {
        key: _normalize_entry(entry)
        for key, entry in expected.items()
        if not any(key.startswith(f"{m}.") for m in NOT_IMPORTED)
    }
    return differences(expected, current)


def test_the_signatures_are_the_snapshot():
    current = _current_in_a_clean_process()
    if os.environ.get("BEANIE_UPDATE_SURFACE"):
        assert not NOT_IMPORTED, (
            "install the extras first, or the snapshot loses the names of "
            f"{sorted(NOT_IMPORTED)}. In the shared venv every extra is "
            "there: run it from your worktree as BEANIE_UPDATE_SURFACE=1 "
            "ptest tests/ci/test_public_signatures.py -q -p no:cacheprovider"
        )
        SIGNATURES.write_text(
            json.dumps(current, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        pytest.skip("public_signatures.json rewritten")
    changed = _changes(current)
    assert not changed, (
        "The public API changed:\n  "
        + "\n  ".join(changed)
        + "\nIf this is on purpose, run BEANIE_UPDATE_SURFACE=1 python -m "
        "pytest tests/ci/test_public_signatures.py and post a BREAKING or "
        "DEPRECATED row on BEANI-252."
    )


def test_the_difference_names_old_and_new_signature():
    old = {"m.f": {"kind": "function", "signature": "(a, b)"}}
    new = {"m.f": {"kind": "function", "signature": "(b, a)"}}
    (line,) = differences(old, new)
    assert "(a, b)" in line
    assert "(b, a)" in line
    assert "m.f" in line


def test_a_changed_member_is_found():
    old = {
        "m.C": {
            "kind": "class",
            "signature": "()",
            "members": {"go": {"kind": "method", "signature": "(self, x)"}},
        }
    }
    new = {
        "m.C": {
            "kind": "class",
            "signature": "()",
            "members": {
                "go": {"kind": "async method", "signature": "(self, x)"}
            },
        }
    }
    (line,) = differences(old, new)
    assert "m.C.go" in line
    assert "async method" in line


def test_a_new_and_a_gone_name_are_found():
    assert differences({}, {"m.f": {"kind": "function"}}) == [
        "new public name m.f"
    ]
    assert differences({"m.f": {"kind": "function"}}, {}) == [
        "public name gone: m.f"
    ]


def test_every_public_class_member_is_in_the_snapshot():
    snapshot = json.loads(SIGNATURES.read_text("utf-8"))
    classes = [
        entry
        for entry in snapshot.values()
        if entry["kind"] in ("class", "enum")
    ]
    assert classes
    assert sum(len(entry["members"]) for entry in classes) > 500


def test_an_abstract_method_a_constant_and_a_nested_class_are_recorded():
    import abc

    class Base(abc.ABC):
        limit = 3

        class Inner:
            pass

        @abc.abstractmethod
        def run(self, x: int) -> None: ...

        @property
        @abc.abstractmethod
        def name(self) -> str: ...

    run = _member(Base, "run")
    assert run is not None
    assert run["abstract"] == "yes"
    assert run["kind"] == "method"
    name = _member(Base, "name")
    assert name is not None
    assert name["abstract"] == "yes"

    class Holder(abc.ABC):
        @classmethod
        @abc.abstractmethod
        def make(cls) -> None: ...

        @staticmethod
        @abc.abstractmethod
        def build() -> None: ...

    for member in ("make", "build"):
        described = _member(Holder, member)
        assert described is not None
        assert described["abstract"] == "yes"
    assert _member(Base, "limit") == {"kind": "attribute", "type": "int"}
    assert _member(Base, "Inner") == {"kind": "nested class"}


async def test_the_snapshot_does_not_depend_on_an_initialised_model():
    """BEANI-1879: a model that this process initialised has other members
    than a fresh one; the comparison is made in a clean process, so the order
    of the tests does not matter."""
    from beanie.queue import ScheduledTask, Task
    from tests.support.database import init

    async with init(Task, ScheduledTask):
        assert not _changes()
