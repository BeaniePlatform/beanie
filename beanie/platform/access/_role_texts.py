"""
The words the role form, the role summary, the list of roles and the docs say
about a role: ONE source, so that a text cannot differ
from place to place. The words of the direct notebook right live in
`beanie.notebook._right`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from beanie._rights import Group, Right
from beanie._rights_patterns import UNMATCHED_COLLECTION_NOTE, Matcher, Name
from beanie.platform.access._role import AccessRole, Collections

_PHRASES = {
    Right.READ: "view",
    Right.QUERY: "query",
    Right.EXPORT: "export",
    Right.HISTORY: "see History",
    Right.CREATE: "add",
    Right.EDIT: "change",
    Right.DELETE: "delete",
}
_NOT_DOCUMENTS = {Right.HISTORY}
_DATA = tuple(r for r in Right if r.group is Group.DATA)


def _and(items: Sequence[str]) -> str:
    if len(items) < 2:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def clause(rights: Iterable[Right]) -> str:
    """`may view, query and change documents.` for a set of data rights."""
    wanted = frozenset(rights)
    held = [r for r in _DATA if r in wanted]
    if not held:
        return "has no right here."
    on_documents = [_PHRASES[r] for r in held if r not in _NOT_DOCUMENTS]
    others = [_PHRASES[r] for r in held if r in _NOT_DOCUMENTS]
    words = _and(on_documents)
    if on_documents:
        words += " documents"
    if others:
        words = _and([words, *others]) if on_documents else _and(others)
    return f"may {words}."


def matches(
    matcher: Matcher,
    names: Iterable[str],
) -> list[str]:
    """The collections a matcher names among these names."""
    return sorted(n for n in names if matcher.matches(n))


@dataclass(frozen=True, slots=True)
class Line:
    label: str
    text: str
    tone: str = ""  # "", "warn" or "danger"


def _matcher_text(matcher: Matcher) -> str:
    return (
        matcher.name
        if isinstance(matcher, Name)
        else f"{matcher.prefix}... (every name that starts so)"
    )


def summary(
    role: AccessRole,
    names: Iterable[str] = (),
    free: Collection[str] = (),
    *,
    notebook_line: str | None = None,
) -> list[Line]:
    """The sentences of a role: its collections, what it never reaches, what
    it may do, then the tools. `names` are the collections there are, `free`
    those whose models hold no `Sensitive[T]`."""
    names = tuple(names)
    lines: list[Line] = []
    match role.collections:
        case Collections.ALL:
            lines.append(Line("Collections", "every collection."))
        case Collections.NON_SENSITIVE:
            count = sum(1 for n in names if n in free)
            lines.append(
                Line(
                    "Collections",
                    f"every collection without sensitive data ({count}).",
                )
            )
        case Collections.SELECTED:
            for matcher in role.select:
                count = len(matches(matcher, names))
                text = _matcher_text(matcher)
                if count == 0:
                    lines.append(
                        Line(
                            text,
                            UNMATCHED_COLLECTION_NOTE,
                            "warn",
                        )
                    )
                else:
                    lines.append(Line("Collection", f"{text} ({count})."))
    for matcher in role.exclude:
        lines.append(Line("Never", f"{_matcher_text(matcher)}.", "warn"))
    data = [r for r in role.rights if isinstance(r, Right) and r in _DATA]
    lines.append(
        Line(
            "Ceiling",
            f"{role.mode.value}: " + clause(data),
        )
    )
    if Right.ASSISTANT in role.rights:
        lines.append(Line("Tools", "may use the assistant."))
    if Right.NOTEBOOK in role.rights and notebook_line:
        lines.append(Line("Notebook", notebook_line, "danger"))
    admin = [
        r.label.lower()
        for r in Right
        if r.group is Group.ADMIN and r in role.rights
    ]
    if admin:
        lines.append(Line("Administration", f"may {_and(admin)}.", "danger"))
    return lines
