"""Scan the licenses of the dependencies of Beanie.

    python scripts/scan_licenses.py --python /path/to/env/python --profile runtime

`--python` is the interpreter of an environment that holds ONLY Beanie, its
native package and the extras to scan (made for this, like the SBOM). For a
folder of installed packages use `--path DIR` instead.

The policy is data: scripts/licenses/license-policy.toml (allowed, forbidden,
needs a decision) and scripts/licenses/license-exceptions.toml (signed by a
maintainer). The scanner fails on a
forbidden license and on UNKNOWN,
warns on "needs a decision", and fails when the license of a package changed
since the previous build (`--previous report.json`). It prints the table, and
can write it as Markdown and JSON for the artifact of a build.

The licenses are read from the metadata of the installed packages with the
standard library (importlib.metadata): the expression of the metadata (PEP
639) first, then a short License field that is an SPDX identifier or a known
name. After them comes the text of the license that the package ships (the
LICENSE, LICENCE and COPYING files of its dist-info, and a License field that
holds a whole text): it names a license only when, after the normalisation of
`normal_text`, it is exactly one of the texts of scripts/license-texts.toml
(not part of the policy); any other text, or files that name different
licenses, is UNKNOWN and the reason names the file. A license that is only in
the classifiers is UNKNOWN. A human reviewer reads the text of a license; this tool
decides what to do with what the metadata says. The text rules are a
recognition aid, not a legal reading: a copyright line that carries a
restriction in words that STOP_WORDS does not know would be dropped, so a
signed exception or a human read is the final gate. Exit code: 0 all fine
(warnings allowed), 1 a failure, 2 a broken
policy, exceptions file or environment.
"""

import argparse
import ast
import datetime
import fnmatch
import hashlib
import inspect
import json
import re
import subprocess
import sys
import tomllib
import unicodedata
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ("runtime", "tools")
RANK = {"allow": 0, "review": 1, "deny": 2, "unknown": 3}
STATUS = {
    "allow": "ok",
    "review": "warn",
    "deny": "fail",
    "unknown": "fail",
    "pending": "pending",
}
PENDING_DAYS = 30
TEXT_FIELD = "METADATA"
TOKEN = re.compile(r"\(|\)|[A-Za-z0-9.+:_-]+")
FIELDS = (
    "package",
    "versions",
    "spdx",
    "where",
    "reason",
    "approved_by",
    "date",
    "review_by",
    "license_url",
    "license_sha256",
    "read_on",
    "template_spdx",
    "matches_pypi",
)
OPTIONAL_EXCEPTION_FIELDS = ("remarks",)


class LicenseScanError(Exception):
    """The policy, the exceptions file or the environment can not be used."""


@dataclass(frozen=True)
class Dist:
    """What the metadata of an installed package says about its license."""

    name: str
    version: str
    expression: str | None
    license_field: str | None
    classifiers: tuple[str, ...]
    top_level: tuple[str, ...] = ()
    license_texts: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class Policy:
    allow: tuple[str, ...]
    deny: tuple[str, ...]
    review: tuple[str, ...]
    tools_fail: tuple[str, ...]
    never: tuple[str, ...]
    not_embedded: tuple[str, ...]
    approvers: tuple[str, ...]
    trusted_sources: tuple[str, ...]
    pending_sources: tuple[str, ...]
    pending_days: int
    skip: tuple[str, ...]
    aliases: dict[str, str]
    classifiers: dict[str, str]
    classifiers_red: tuple[str, ...]


@dataclass(frozen=True)
class Exception_:
    package: str
    versions: SpecifierSet
    spdx: str
    where: str
    reason: str
    approved_by: str
    date: datetime.date
    review_by: datetime.date
    license_url: str
    license_sha256: str
    read_on: datetime.date
    template_spdx: str
    matches_pypi: str


@dataclass(frozen=True)
class Row:
    name: str
    version: str
    license: str
    source: str
    status: str
    reason: str


def canon(name: str) -> str:
    """The name of a package in one spelling (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


# --------------------------------------------------------------- the policy

LIST_MARKER = re.compile(r"^\s*(#+\s*|[*+\u2022-]\s+|\d+[.)]\s+)")
BRACKETS = str.maketrans("", "", "[]{}")
MARKDOWN_LINK = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")
PLACEHOLDER = re.compile(r"[<\[{][^>\]}]*[>\]}]")
RIGHTS_RESERVED = re.compile(
    r"\s*\.?\s*all rights reserved\.?$", re.IGNORECASE
)
COPYRIGHT_START = re.compile(
    r"copyright(\s*(\(c\)|\u00a9))?\s+", re.IGNORECASE
)
ABBREVIATION = re.compile(r"\b(inc|ltd|co|corp|llc|jr|sr)\.", re.IGNORECASE)
HOLDER_WORDS = frozenset(
    ("and", "of", "the", "de", "van", "von", "la", "y", "e", "&")
    + ("contributors", "authors", "others")
)
# Words that no name of a holder needs and that a restriction needs. A line
# with one of them (in a word, a link, a placeholder; split on every
# non-letter) is license text, not a copyright line. A false rejection costs
# a manual read; a false acceptance would pass a restriction, so the list errs
# wide ("free": the Free Software Foundation is read by a human). It cannot
# be complete: the scanner is a recognition aid, and a signed exception or a
# human read is the final gate.
STOP_WORDS = frozenset(
    {
        "is",
        "are",
        "be",
        "not",
        "no",
        "only",
        "may",
        "shall",
        "must",
        "will",
        "can",
        "use",
        "used",
        "uses",
        "using",
        "user",
        "users",
        "us",
        "prohibited",
        "forbidden",
        "commercial",
        "licensed",
        "license",
        "permission",
        "allowed",
        "without",
        "unless",
        "any",
        "every",
        "this",
        "that",
        "by",
        "for",
        "to",
        "redistribution",
        "warranty",
        "liable",
        "governments",
        "military",
        "banned",
        "bans",
        "ban",
        "banning",
        "free",
        "paid",
        "pay",
        "cannot",
        "cant",
        "wont",
        "mustnt",
        "mustn",
        "isn",
        "shouldn",
        "wouldn",
        "couldn",
        "don",
        "doesn",
        "should",
        "needs",
        "need",
    }
)
# A word that STARTS with one of these is a stop word too (Prohibits,
# Commerce, Permitted, Licensing, Approval, ...), and a text whose letters,
# run together, CONTAIN one of STOP_INSIDE is rejected (NOCOMMERCIAL,
# nocommercialuse).
STOP_STEMS = (
    "prohibit",
    "forbid",
    "commerc",
    "permit",
    "permiss",
    "licen",
    "redistribut",
    "warrant",
    "restrict",
    "allow",
    "approv",
    "unpaid",
    "nonfree",
    "paywall",
    "payment",
)
STOP_INSIDE = (
    "commercial",
    "prohibit",
    "forbid",
    "permission",
    "permit",
    "redistribut",
    "warrant",
    "military",
    "restrict",
)
MAX_COPYRIGHT_LINE = 120
MAX_HOLDER_WORDS = 8
MAX_PLACEHOLDER_WORDS = 4  # "[name of copyright owner]" of the Apache text
MAX_LINK_URL = 80
LINK_URL = re.compile(r"https?://\S+")


def _letters(text: str) -> str:
    """The text with accents and compatibility forms folded away (NFKC, then
    NFKD without the combining marks), so that a look-alike is the letter it
    imitates."""
    folded = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    return "".join(c for c in folded if not unicodedata.combining(c))


def _has_stop_word(text: str) -> bool:
    plain = _letters(text)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", plain)
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", spaced)
    words = re.findall(r"[a-z]+", spaced.lower())
    if any(w in STOP_WORDS or w.startswith(STOP_STEMS) for w in words):
        return True
    return any(
        stem in "".join(re.findall(r"[a-z]+", plain.lower()))
        for stem in STOP_INSIDE
    )


def _is_latin(text: str) -> bool:
    return all(
        unicodedata.name(c, "").startswith("LATIN")
        for c in text
        if c.isalpha()
    )


def _reduced(rest: str) -> str | None:
    """The holder part with markdown links and placeholders reduced to one
    token each, or None when one of them carries more than a name."""
    for text, url in MARKDOWN_LINK.findall(rest):
        if (
            len(url) > MAX_LINK_URL
            or not LINK_URL.fullmatch(url)
            or _has_stop_word(url)
        ):
            return None
        rest = rest.replace(f"[{text}]({url})", text, 1)
    for inner in PLACEHOLDER.findall(rest):
        if len(inner.split()) > MAX_PLACEHOLDER_WORDS or _has_stop_word(inner):
            return None
    return PLACEHOLDER.sub("Placeholder", rest)


def is_copyright_line(line: str) -> bool:
    """True for a line that only names who holds the copyright: the word
    Copyright, then optional (c) or the sign, then years, a placeholder
    and names (words that start with a capital letter or a digit, and the
    joining words of HOLDER_WORDS), and at most a closing full stop. Any
    sentence punctuation, a lower case word, a word of STOP_WORDS or one that
    starts with a STOP_STEMS stem (also inside a link or a placeholder, across
    / and ', in camel case, run together, with a look-alike or accented
    letter), a letter that is not Latin, a word that mixes letters and
    digits, more than
    MAX_HOLDER_WORDS words after the years, an invisible character, or a
    line over MAX_COPYRIGHT_LINE characters is text of the license, not a
    name. A line of the words "All rights reserved" alone counts too."""
    if any(unicodedata.category(c) == "Cf" for c in line):
        return False
    line = unicodedata.normalize("NFKC", line)
    if not _is_latin(line):
        return False
    stripped = " ".join(line.split())
    if RIGHTS_RESERVED.fullmatch(stripped) and stripped.lower().startswith(
        "all"
    ):
        return True
    stripped = RIGHTS_RESERVED.sub("", stripped)
    start = COPYRIGHT_START.match(stripped)
    if start is None or len(stripped) > MAX_COPYRIGHT_LINE:
        return False
    reduced = _reduced(stripped[start.end() :])
    if reduced is None:
        return False
    rest = ABBREVIATION.sub(lambda m: m.group(1), reduced).removesuffix(".")
    if any(mark in rest for mark in ".;:!?()") or _has_stop_word(rest):
        return False
    if any(
        re.search(r"[A-Za-z]", w) and re.search(r"\d", w)
        for w in re.findall(r"[A-Za-z0-9]+", rest)
    ):
        return False
    marked = (
        bool(start.group(1))
        or "Placeholder" in rest
        or any(c.isdigit() for c in rest)
    )
    words = [w for w in rest.replace(",", " ").split() if not w[0].isdigit()]
    return (
        marked
        and bool(rest.strip())
        and len(words) <= MAX_HOLDER_WORDS
        and all(w[0].isupper() or w.lower() in HOLDER_WORDS for w in words)
    )


def normal_text(text: str, titles: Collection[str] = ()) -> str:
    """A license text in the one form that is compared. Ignored, and only
    these: case, white space and wrapping, copyright lines (see
    `is_copyright_line`) and "All rights reserved" lines, markdown heading
    marks and list markers (bullets and numbers), the first line when it is
    exactly one of the listed `titles` ("MIT License"), and square and curly
    brackets (the placeholders of the Apache appendix). Every other word
    counts: a text with one word changed or one paragraph added is another
    text."""
    lines = [
        LIST_MARKER.sub("", line)
        for line in text.splitlines()
        if not is_copyright_line(line)
    ]
    listed = {" ".join(t.lower().split()) for t in titles}
    for index, line in enumerate(lines):
        if line.strip():
            if " ".join(line.lower().split()) in listed:
                del lines[index]
            break
    return " ".join(" ".join(lines).translate(BRACKETS).lower().split())


def _table(data: dict[str, Any], name: str) -> dict[str, Any]:
    table = data.get(name)
    if not isinstance(table, dict):
        raise LicenseScanError(
            f"license policy: the table [{name}] is missing"
        )
    return table


def _strings(table: dict[str, Any], key: str, where: str) -> tuple[str, ...]:
    value = table.get(key)
    if not isinstance(value, list) or not all(
        isinstance(v, str) for v in value
    ):
        raise LicenseScanError(f"license policy: {where} needs a list {key}")
    return tuple(value)


def _days(data: dict[str, Any]) -> int:
    days = data.get("pending_days")
    if not isinstance(days, int) or days <= 0:
        raise LicenseScanError("license policy: pending_days must be a number")
    return days


def load_policy(path: Path) -> Policy:
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise LicenseScanError(f"license policy not found: {path}") from error
    except tomllib.TOMLDecodeError as error:
        raise LicenseScanError(
            f"license policy is not TOML: {error}"
        ) from error
    classifiers = _table(data, "classifiers")
    return Policy(
        allow=_strings(_table(data, "allow"), "ids", "[allow]"),
        deny=_strings(_table(data, "deny"), "patterns", "[deny]"),
        review=_strings(_table(data, "review"), "patterns", "[review]"),
        tools_fail=_strings(_table(data, "tools"), "fails", "[tools]"),
        never=_strings(
            _table(data, "never_excepted"), "patterns", "[never_excepted]"
        ),
        not_embedded=_strings(
            _table(data, "allow"), "not_embedded", "[allow]"
        ),
        approvers=_strings(data, "approvers", "the file"),
        trusted_sources=_strings(data, "trusted_sources", "the file"),
        pending_sources=_strings(data, "pending_sources", "the file"),
        pending_days=_days(data),
        skip=tuple(canon(n) for n in _strings(data, "skip", "the file")),
        aliases={k.lower(): v for k, v in _table(data, "aliases").items()},
        classifiers=dict(_table(classifiers, "pending")),
        classifiers_red=_strings(classifiers, "red", "[classifiers]"),
    )


@dataclass(frozen=True)
class KnownText:
    """A license text of the data file: the normalised body (its titles
    already dropped) and the titles that may head the same text."""

    spdx: str
    titles: tuple[str, ...]
    body: str


def load_texts(path: Path) -> tuple[KnownText, ...]:
    """The known license texts of the data file next to the scanner (it is
    not part of the approved policy). A text that is empty, or the same as
    another entry, is refused."""
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise LicenseScanError(f"license texts not found: {path}") from error
    except tomllib.TOMLDecodeError as error:
        raise LicenseScanError(
            f"license texts are not TOML: {error}"
        ) from error
    known: dict[str, KnownText] = {}
    for entry in data.get("text", []):
        titles = tuple(entry["titles"])
        item = KnownText(
            entry["spdx"], titles, normal_text(entry["body"], titles)
        )
        if not item.body:
            raise LicenseScanError(f"license text of {item.spdx} is empty")
        if item.body in known:
            raise LicenseScanError(
                f"license texts of {known[item.body].spdx} and {item.spdx} "
                "are the same text"
            )
        known[item.body] = item
    return tuple(known.values())


def _matches(identifier: str, patterns: Sequence[str]) -> bool:
    lowered = identifier.lower()
    bare = lowered.removesuffix("+")
    return any(
        fnmatch.fnmatchcase(candidate, pattern.lower())
        for pattern in patterns
        for candidate in (lowered, bare)
    )


def _leaf(identifier: str, policy: Policy, profile: str) -> str | None:
    """allow, review or deny for one identifier; None if no list names it."""
    if identifier.lower() in {i.lower() for i in policy.allow}:
        return "allow"
    if _matches(identifier, policy.deny):
        # the profile tools fails only on what the policy names there
        relaxed = profile == "tools" and not _matches(
            identifier, policy.tools_fail
        )
        return "review" if relaxed else "deny"
    if _matches(identifier, policy.review):
        return "review"
    return None


class _Parser:
    """SPDX expression: `A OR B`, `A AND B`, `A WITH exception`, brackets."""

    def __init__(self, text: str, leaf: Callable[[str], str | None]) -> None:
        self.tokens = TOKEN.findall(text)
        if "".join(self.tokens) != re.sub(r"\s+", "", text):
            raise ValueError("a character that is not part of an expression")
        self.at = 0
        self.leaf = leaf

    def peek(self) -> str | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def word(self, word: str) -> bool:
        found = self.peek()
        if found is not None and found.upper() == word:
            self.at += 1
            return True
        return False

    def parse(self) -> str:
        result = self.expression()
        if self.peek() is not None:
            raise ValueError("more text after the expression")
        return result

    def expression(self) -> str:
        results = [self.conjunction()]
        while self.word("OR"):
            results.append(self.conjunction())
        return min(results, key=RANK.__getitem__)

    def conjunction(self) -> str:
        results = [self.atom()]
        while self.word("AND"):
            results.append(self.atom())
        return max(results, key=RANK.__getitem__)  # all parts must be fine

    def atom(self) -> str:
        token = self.peek()
        if token is None:
            raise ValueError("the expression ends too early")
        self.at += 1
        if token == "(":
            inner = self.expression()
            if self.peek() != ")":
                raise ValueError("a bracket is not closed")
            self.at += 1
            return inner
        if token == ")" or token.upper() in ("AND", "OR", "WITH"):
            raise ValueError(f"unexpected {token}")
        if self.word("WITH"):
            if self.peek() is None:
                raise ValueError("WITH needs an exception name")
            self.at += 1  # the exception is part of the license, same verdict
        found = self.leaf(token)
        if found is not None:
            return found
        if token.upper() == "UNKNOWN" or token.lower().startswith(
            "licenseref-"
        ):
            return "unknown"
        return "review"  # a rare license that no list names: a decision


def classify(expression: str, policy: Policy, profile: str) -> str:
    """allow, review (needs a decision), deny or unknown, for an expression."""
    if profile not in PROFILES:
        raise LicenseScanError(f"profile must be one of {', '.join(PROFILES)}")
    if not expression.strip():
        return "unknown"
    try:
        return _Parser(
            expression, lambda token: _leaf(token, policy, profile)
        ).parse()
    except ValueError:
        return "unknown"


def _known(expression: str, policy: Policy) -> bool:
    """True when every identifier of the expression is named by a list."""
    words = TOKEN.findall(expression)
    if "".join(words) != re.sub(r"\s+", "", expression) or not words:
        return False
    ids = [
        w
        for w in words
        if w not in "()" and w.upper() not in ("AND", "OR", "WITH")
    ]
    return bool(ids) and all(
        _leaf(i, policy, "runtime") is not None for i in ids
    )


def license_of(
    dist: Dist, policy: Policy, texts: Sequence[KnownText] = ()
) -> tuple[str | None, str]:
    """The license a package declares, and where it was read from."""
    if dist.expression and dist.expression.strip():
        return dist.expression.strip(), "license-expression"
    text = (dist.license_field or "").strip()
    if text and "\n" not in text and len(text) <= 100:
        named = policy.aliases.get(text.lower())
        if named is not None:
            return named, "license-field"
        if _known(text, policy):
            return text, "license-field"
    named, _problem = text_license(dist, texts)
    if named is not None:
        files = all(label == TEXT_FIELD for label, _, _ in dist.license_texts)
        return named, "license-text" if files else "license-file"
    state, guesses = classifier_state(dist, policy)
    if state == "pending":
        return " OR ".join(guesses), "classifier"
    return None, "none"


def text_license(
    dist: Dist, texts: Sequence[KnownText]
) -> tuple[str | None, str]:
    """The license that the texts of the package name, or why they name none.
    Every text must be exactly a known text, and all must name one license."""
    named: dict[str, str] = {}
    problems: list[str] = []
    for label, text, problem in dist.license_texts:
        if problem:
            problems.append(f"{label} {problem}")
        elif not normal_text(text):
            problems.append(f"{label} is empty")
        else:
            exact = [
                k.spdx for k in texts if normal_text(text, k.titles) == k.body
            ]
            inside = [
                k.spdx for k in texts if k.body in normal_text(text, k.titles)
            ]
            if exact:
                named[label] = exact[0]
            elif inside:
                problems.append(
                    f"{label} has extra text beside the {inside[0]} text"
                )
            else:
                known = ", ".join(sorted({k.spdx for k in texts}))
                problems.append(
                    f"{label} is not one of the known license texts ({known})"
                )
    if problems:
        return None, "the text must be read: " + "; ".join(problems)
    if len(set(named.values())) > 1:
        shown = ", ".join(f"{k} is {v}" for k, v in named.items())
        return None, f"the license texts name different licenses ({shown})"
    return (next(iter(named.values())) if named else None), ""


def classifier_state(
    dist: Dist, policy: Policy
) -> tuple[str, tuple[str, ...]]:
    """none (no license classifier), pending (every one is clear) or red (one
    is not: no name, proprietary, public domain, GNU, or one we do not know),
    with the guesses of the clear ones."""
    found = [c for c in dist.classifiers if c.startswith("License ::")]
    if not found:
        return "none", ()
    guesses = tuple(
        sorted(
            {policy.classifiers[c] for c in found if c in policy.classifiers}
        )
    )
    clear = all(c in policy.classifiers for c in found)
    red = any(_matches(c, policy.classifiers_red) for c in found)
    if red or not clear:
        return "red", guesses
    return "pending", guesses


def _agrees(spdx: str, guesses: Sequence[str]) -> bool:
    """True when a clear classifier names one of the ids of the license."""
    ids = [
        w
        for w in TOKEN.findall(spdx)
        if w not in "()" and w.upper() not in ("AND", "OR", "WITH")
    ]
    return any(
        fnmatch.fnmatchcase(i.lower().removesuffix("+"), g.lower())
        for i in ids
        for g in guesses
    )


# ---------------------------------------------------------------- exceptions


def _date(value: Any, field: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError as error:
        raise LicenseScanError(
            f"exception: {field} must be a date like 2026-12-02, not {value!r}"
        ) from error


def _check_text_read(label: str, entry: dict[str, Any]) -> None:
    """An exception rests on the text of the license that somebody read."""
    if not str(entry["license_url"]).startswith("https://"):
        raise LicenseScanError(
            f"exception {label}: license_url must be an https address of the "
            "LICENSE file on a tag or a commit"
        )
    if not SHA256.fullmatch(str(entry["license_sha256"])):
        raise LicenseScanError(
            f"exception {label}: license_sha256 must be 64 hexadecimal "
            "characters"
        )
    if entry["matches_pypi"] not in ("yes", "no", "unknown"):
        raise LicenseScanError(
            f"exception {label}: matches_pypi must be yes, no or unknown"
        )


def load_exceptions(path: Path, policy: Policy) -> list[Exception_]:
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise LicenseScanError(f"exceptions file not found: {path}") from error
    except tomllib.TOMLDecodeError as error:
        raise LicenseScanError(
            f"exceptions file is not TOML: {error}"
        ) from error
    extra = set(data) - {"exception"}
    if extra:
        raise LicenseScanError(
            f"exceptions file: unknown table {sorted(extra)}"
        )
    found = []
    for entry in data.get("exception", []):
        label = entry.get("package", "?")
        for field in entry:
            if field not in FIELDS + OPTIONAL_EXCEPTION_FIELDS:
                raise LicenseScanError(
                    f"exception {label}: unknown field {field}"
                )
        for field in FIELDS:
            if not str(entry.get(field, "")).strip():
                raise LicenseScanError(
                    f"exception {label}: {field} is missing"
                )
        _check_text_read(label, entry)
        if entry["approved_by"] not in policy.approvers:
            raise LicenseScanError(
                f"exception {label}: approved_by must be one of "
                f"{', '.join(policy.approvers)}, not {entry['approved_by']!r}"
            )
        try:
            versions = SpecifierSet(entry["versions"])
        except InvalidSpecifier as error:
            raise LicenseScanError(
                f"exception {label}: versions is not a version specifier: "
                f"{entry['versions']!r}"
            ) from error
        found.append(
            Exception_(
                package=canon(entry["package"]),
                versions=versions,
                spdx=entry["spdx"],
                where=entry["where"],
                reason=entry["reason"],
                approved_by=entry["approved_by"],
                date=_date(entry["date"], "date"),
                review_by=_date(entry["review_by"], "review_by"),
                license_url=entry["license_url"],
                license_sha256=entry["license_sha256"],
                read_on=_date(entry["read_on"], "read_on"),
                template_spdx=entry["template_spdx"],
                matches_pypi=entry["matches_pypi"],
            )
        )
    return found


def _exception_for(
    found: list[Exception_], name: str, version: str, spdx: str
) -> Exception_ | None:
    try:
        parsed = Version(version)
    except InvalidVersion:
        return None
    for item in found:
        if (
            item.package == canon(name)
            and item.spdx.lower() == spdx.lower()
            and item.versions.contains(parsed, prereleases=True)
        ):
            return item
    return None


# ------------------------------------------------------------- the baseline


@dataclass(frozen=True)
class Pending:
    """A package that waits for its license text to be read: since when, and
    until when (a term of 30 days)."""

    since: datetime.date
    due: datetime.date


BASELINE_FIELDS = ("package", "spdx", "since", "due")


def load_baseline(path: Path, days: int = PENDING_DAYS) -> dict[str, Pending]:
    """The pending packages with their dates; a missing file is empty."""
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as error:
        raise LicenseScanError(f"baseline is not TOML: {error}") from error
    found: dict[str, Pending] = {}
    for entry in data.get("pending", []):
        label = str(entry.get("package", "?"))
        for field in entry:
            if field not in BASELINE_FIELDS:
                raise LicenseScanError(
                    f"baseline {label}: unknown field {field}"
                )
        for field in BASELINE_FIELDS:
            if not str(entry.get(field, "")).strip():
                raise LicenseScanError(f"baseline {label}: {field} is missing")
        since = _date(entry["since"], "since")
        due = _date(entry["due"], "due")
        if due != since + datetime.timedelta(days=days):
            raise LicenseScanError(
                f"baseline {label}: due must be {days} days after since"
            )
        if canon(label) in found:
            raise LicenseScanError(f"baseline {label}: listed twice")
        found[canon(label)] = Pending(since, due)
    return found


def write_baseline(
    path: Path,
    rows: Sequence["Row"],
    existing: dict[str, Pending],
    today: datetime.date,
    days: int = PENDING_DAYS,
) -> None:
    """Write the pending packages: a new one starts today, one that is
    already there keeps its dates, one that is resolved leaves."""
    lines = [
        "# Packages whose license is only in a clear classifier: the text of the",
        "# license must be read within 30 days. A warning on a",
        "# branch, a failure in a release and when the term has ended.",
        "# Written by: python scripts/scan_licenses.py --write-baseline",
        "",
    ]
    for row in rows:
        key = canon(row.name)
        keep = key in existing and row.status == "fail"
        if row.status != "pending" and not keep:
            continue
        old = existing.get(key)
        since = old.since if old else today
        due = old.due if old else today + datetime.timedelta(days=days)
        lines += [
            "[[pending]]",
            f'package = "{row.name}"',
            f'spdx = "{row.license}"',
            f'since = "{since}"',
            f'due = "{due}"',
            "",
        ]
    Path(path).write_text("\n".join(lines), encoding="utf-8")


# --------------------------------------------------------------- the scan


def evaluate(
    dists: Sequence[Dist],
    policy: Policy,
    exceptions: list[Exception_],
    profile: str,
    today: datetime.date,
    previous: dict[str, str] | None = None,
    baseline: dict[str, Pending] | None = None,
    imported: Collection[str] = frozenset(),
    texts: Sequence[KnownText] = (),
) -> list[Row]:
    """One row for each package that is not ours, sorted by the name."""
    rows = []
    for dist in sorted(dists, key=lambda d: canon(d.name)):
        if canon(dist.name) in policy.skip:
            continue
        spdx, source = license_of(dist, policy, texts)
        state, guesses = classifier_state(dist, policy)
        shown = spdx or "UNKNOWN"
        if spdx is None:
            verdict = "unknown"
            reason = (
                "the classifier is not a clear license: the text must be read"
                if state == "red"
                else text_license(dist, texts)[1]
                or "no license in the metadata"
            )
        elif source in policy.pending_sources:
            verdict = "pending"
            reason = "the license is only in a classifier"
        elif guesses and not _agrees(spdx, guesses):
            verdict = "unknown"
            reason = "a classifier contradicts the license of the metadata"
        else:
            verdict = classify(spdx, policy, profile)
            reason = {
                "allow": "",
                "review": "needs a decision (maintainer review)",
                "deny": "on the deny list",
                "unknown": "not a license the scanner can read",
            }[verdict]
        status = STATUS[verdict]
        if profile == "tools" and verdict == "unknown":
            # a tool of ours only fails when the shipped code imports it
            if set(dist.top_level) & set(imported):
                reason += " (the shipped code imports it)"
            else:
                status = "warn"
        if status != "ok":
            status, reason = _apply_exception(
                exceptions, policy, dist, shown, status, reason, today
            )
        if status == "pending":
            status, reason = _pending_term(dist, baseline or {}, today, reason)
        before = (previous or {}).get(canon(dist.name))
        if before is not None and before != shown:
            status = "fail"
            reason = f"the license changed from {before} to {shown}"
        rows.append(
            Row(dist.name, dist.version, shown, source, status, reason)
        )
    return rows


def _pending_term(
    dist: Dist,
    baseline: dict[str, Pending],
    today: datetime.date,
    reason: str,
) -> tuple[str, str]:
    """The term of 30 days to read the text of the license of a package."""
    entry = baseline.get(canon(dist.name))
    if entry is None:
        return (
            "pending",
            f"{reason}: the text must be read; not in the baseline yet "
            "(--write-baseline)",
        )
    if today > entry.due:
        return (
            "fail",
            f"{reason}: the term to read the text ended on {entry.due}",
        )
    return "pending", f"{reason}: the text must be read, due {entry.due}"


def _requires_never(shown: str, policy: Policy) -> bool:
    """True when the license cannot be had without a never-excepted one: AGPL
    or SSPL anywhere in an AND, in brackets or with an exception name; an OR
    with a free choice does not need it."""
    try:
        verdict = _Parser(
            shown,
            lambda token: "deny" if _matches(token, policy.never) else "allow",
        ).parse()
    except ValueError:
        return _matches(shown, policy.never)
    return verdict == "deny"


def _apply_exception(
    exceptions: list[Exception_],
    policy: Policy,
    dist: Dist,
    shown: str,
    status: str,
    reason: str,
    today: datetime.date,
) -> tuple[str, str]:
    item = _exception_for(exceptions, dist.name, dist.version, shown)
    if item is None:
        return status, reason
    if _requires_never(shown, policy):
        return "fail", f"{shown} is never allowed, not even as an exception"
    if today > item.review_by:
        return (
            "fail",
            f"the review date of the exception ({item.review_by}) has passed",
        )
    return (
        "exception",
        f"{item.reason} (signed by {item.approved_by}; "
        f"text read on {item.read_on})",
    )


def imported_names(root: Path) -> set[str]:
    """The top-level names that the Python files of beanie/ import."""
    names: set[str] = set()
    for path in (Path(root) / "beanie").rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, ValueError, OSError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0] for a in node.names)
            elif (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module
            ):
                names.add(node.module.split(".")[0])
    return names


def load_previous(path: Path) -> dict[str, str]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {canon(p["name"]): p["license"] for p in data["packages"]}


# --------------------------------------------------------- reading the world


def _collect(paths: Sequence[str] | None) -> list[dict[str, Any]]:
    """The license data of every installed package (standard library only:
    the same text runs inside the environment that is scanned)."""
    import importlib.metadata as metadata
    import pathlib
    import re as regex

    found: dict[str, dict[str, Any]] = {}
    installed = (
        metadata.distributions(path=list(paths))
        if paths
        else metadata.distributions()
    )
    for dist in installed:
        name = dist.metadata.get("Name")
        if not name:
            continue
        key = regex.sub(r"[-_.]+", "-", name).lower()
        if key in found:
            continue
        top = dist.read_text("top_level.txt")
        names = {t.strip() for t in (top or "").split() if t.strip()}
        if not names:
            for f in dist.files or []:
                first = f.parts[0]
                if first == ".." or first.endswith(
                    (".dist-info", ".egg-info", ".data")
                ):
                    continue
                names.add(first.removesuffix(".py"))
        tops = sorted(names - {"__pycache__"})
        limit = 100_000  # bytes; a larger file is never cut, it is UNKNOWN
        texts = []
        field = dist.metadata.get("License") or ""
        if "\n" in field or len(field) > 100:
            too_big = (
                f"is larger than {limit} bytes" if len(field) > limit else ""
            )
            texts.append(["METADATA", "" if too_big else field, too_big])
        for f in dist.files or []:
            inside = len(f.parts) == 2 or (
                len(f.parts) in (3, 4, 5) and f.parts[1] == "licenses"
            )
            if not (
                inside and f.parts[0].endswith((".dist-info", ".egg-info"))
            ):
                continue
            if not f.name.lower().startswith(
                ("license", "licence", "copying")
            ):
                continue
            label = "/".join(f.parts[1:])
            try:
                path = pathlib.Path(str(dist.locate_file(f)))
                if path.stat().st_size > limit:
                    texts.append([label, "", f"is larger than {limit} bytes"])
                    continue
                raw = path.read_bytes()
            except OSError:
                texts.append([label, "", "could not be read"])
                continue
            try:
                texts.append([label, raw.decode("utf-8-sig"), ""])
            except UnicodeDecodeError:
                texts.append([label, "", "is not UTF-8 text"])
        found[key] = {
            "name": name,
            "version": dist.version or "",
            "top_level": tops,
            "expression": dist.metadata.get("License-Expression"),
            "license_field": dist.metadata.get("License"),
            "classifiers": [
                c
                for c in (dist.metadata.get_all("Classifier") or [])
                if c.startswith("License ::")
            ],
            "license_texts": texts,
        }
    return list(found.values())


def _dists(items: list[dict[str, Any]]) -> list[Dist]:
    return [
        Dist(
            name=i["name"],
            version=i["version"],
            expression=i["expression"],
            license_field=i["license_field"],
            classifiers=tuple(i["classifiers"]),
            top_level=tuple(i["top_level"]),
            license_texts=tuple((a, b, c) for a, b, c in i["license_texts"]),
        )
        for i in items
    ]


def read_dists(paths: Sequence[Path] | None = None) -> list[Dist]:
    """The packages installed in the folders (or in this interpreter)."""
    return _dists(_collect([str(p) for p in paths] if paths else None))


def read_env(python: str) -> list[Dist]:
    """The packages installed in the environment of an interpreter."""
    code = (
        "from __future__ import annotations\n"
        + inspect.getsource(_collect)
        + "\nimport json\nprint(json.dumps(_collect(None)))\n"
    )
    try:
        run = subprocess.run(
            [python, "-c", code], capture_output=True, text=True, check=False
        )
    except OSError as error:
        raise LicenseScanError(f"interpreter not found: {python}") from error
    if run.returncode != 0:
        raise LicenseScanError(
            f"the interpreter {python} could not list its packages: "
            f"{run.stderr.strip()[-300:]}"
        )
    return _dists(json.loads(run.stdout))


# ------------------------------------------------- files inside the wheel

VENDORED_REQUIRED = {
    "vendored": ("name", "version", "spdx", "license_file", "sha256"),
    "license-text": ("of", "sha256"),
    "own": (),
    "logo-undecided": (),
}
NOT_LISTED_SUFFIXES = (".py", ".html", ".pyc")
TEXT_SUFFIXES = (".txt", ".svg", ".css", ".js", ".json", ".md", ".typed")
SHA256 = re.compile(r"[0-9a-f]{64}")
ICONS = "beanie/platform/admin/templates/_icons.html"


@dataclass(frozen=True)
class Vendored:
    """A record of third_party/vendored.json: a file of the package that is
    not Python code or a template (or the icons drawn in a template)."""

    path: str
    kind: str
    name: str
    version: str
    spdx: str
    license_file: str
    sha256: str


def _record_text(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise LicenseScanError(f"vendored record not found: {path}") from error
    except json.JSONDecodeError as error:
        raise LicenseScanError(
            f"vendored record is not JSON: {error}"
        ) from error
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        raise LicenseScanError("vendored record: the list files is missing")
    return data


def load_vendored(path: Path) -> list[Vendored]:
    """The records of third_party/vendored.json: the one list of
    the files of other people in the wheel."""
    data = _record_text(path)
    found: list[Vendored] = []
    seen: set[str] = set()
    for entry in data["files"]:
        label = str(entry.get("path", "")).strip()
        if not label:
            raise LicenseScanError("vendored record: path is missing")
        kind = entry.get("kind")
        if kind not in VENDORED_REQUIRED:
            raise LicenseScanError(
                f"vendored {label}: kind must be one of "
                f"{', '.join(VENDORED_REQUIRED)}"
            )
        for field in VENDORED_REQUIRED[kind]:
            if not str(entry.get(field, "")).strip():
                raise LicenseScanError(f"vendored {label}: {field} is missing")
        digest = str(entry.get("sha256", ""))
        if digest and not SHA256.fullmatch(digest):
            raise LicenseScanError(
                f"vendored {label}: sha256 must be 64 hexadecimal characters"
            )
        if label in seen:
            raise LicenseScanError(f"vendored {label}: listed twice")
        seen.add(label)
        found.append(
            Vendored(
                path=label,
                kind=kind,
                name=str(entry.get("name") or entry.get("of") or ""),
                version=str(entry.get("version", "")),
                spdx=str(entry.get("spdx", "")),
                license_file=str(entry.get("license_file", "")),
                sha256=digest,
            )
        )
    lucide = data.get("lucide")
    if isinstance(lucide, dict):
        found.append(
            Vendored(
                path=ICONS,
                kind="vendored",
                name="Lucide icons",
                version=str(lucide.get("tag", "")),
                spdx=str(lucide.get("spdx", "")),
                license_file=str(lucide.get("license_file", "")),
                sha256="",
            )
        )
    return found


def shipped_files(root: Path) -> list[str]:
    """The files of the package folder that need an entry, sorted."""
    base = Path(root) / "beanie"
    return sorted(
        p.relative_to(root).as_posix()
        for p in base.rglob("*")
        if p.is_file() and p.suffix not in NOT_LISTED_SUFFIXES
    )


def _digest(path: Path) -> str:
    """SHA256 of a file; a text file is taken with LF line ends (a checkout
    on Windows may write CRLF)."""
    data = path.read_bytes()
    if path.suffix in TEXT_SUFFIXES or path.name.endswith("LICENSE"):
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def check_vendored(
    root: Path, entries: Sequence[Vendored], policy: Policy, profile: str
) -> list[Row]:
    """One row for each recorded file and for each file without a record."""
    root = Path(root)
    used = {e.license_file for e in entries if e.kind == "vendored"}
    rows = []
    for item in entries:
        problems = []
        target = root / item.path
        if not target.is_file():
            problems.append("recorded, but not in the package")
        elif item.sha256 and _digest(target) != item.sha256:
            problems.append(
                "SHA256 differs from the record: the file changed, update "
                "the record on purpose (source, license, hash)"
            )
        if item.kind == "vendored":
            if not (root / item.license_file).is_file():
                problems.append(f"license file {item.license_file} is missing")
        if item.kind == "license-text" and item.path not in used:
            problems.append("no file uses it as its license file")
        verdict = "allow"
        if item.kind == "vendored" and item.spdx:
            verdict = classify(item.spdx, policy, profile)
            if verdict == "allow" and _matches(item.spdx, policy.not_embedded):
                verdict = "review"  # allowed as a class, not when embedded
        elif item.kind in ("vendored", "logo-undecided"):
            verdict = "pending"
        status = "fail" if problems else STATUS[verdict]
        reason = "; ".join(problems)
        if not problems:
            reason = _vendored_reason(item, verdict)
        shown = {
            "vendored": item.spdx or "UNKNOWN",
            "license-text": "license text",
            "own": "ours",
            "logo-undecided": "undecided",
        }[item.kind]
        rows.append(
            Row(item.path, item.version, shown, "vendored", status, reason)
        )
    recorded = {e.path for e in entries}
    for path in shipped_files(root):
        if path not in recorded:
            rows.append(
                Row(
                    path,
                    "",
                    "UNKNOWN",
                    "vendored",
                    "fail",
                    "no record in third_party/vendored.json: a new file "
                    "needs its source, license and SHA256",
                )
            )
    return sorted(rows, key=lambda r: r.name)


def _vendored_reason(item: Vendored, verdict: str) -> str:
    if verdict == "pending" and item.kind == "logo-undecided":
        return "the author of the file is not recorded: Roman decides"
    if verdict == "pending":
        return "no spdx in the record: the license must be written there"
    return {
        "allow": "",
        "review": "needs a decision (maintainer review)",
        "deny": "on the deny list",
        "unknown": "not a license the scanner can read",
    }[verdict]


# ------------------------------------------------------------------------ npm


def _read_json_object(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise LicenseScanError(
            f"npm manifest not found: {path}. "
            "Hint: pass a directory containing package.json."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise LicenseScanError(
            f"cannot read {path}: {error}. "
            f"Hint: fix the JSON syntax in {path.name}."
        ) from error
    if not isinstance(data, dict):
        raise LicenseScanError(
            f"{path}: expected a JSON object. "
            f"Hint: ensure {path.name} contains a top-level JSON object."
        )
    return data


def read_npm_packages(npm_dir: Path) -> list[tuple[str, str, str]]:
    """Read direct npm dependencies from `package.json`, resolving versions
    and SPDX licenses from `node_modules/` or `package-lock.json`."""
    base = Path(npm_dir)
    manifest = _read_json_object(base / "package.json")
    declared: dict[str, str] = {}
    for section in ("dependencies", "devDependencies"):
        group = manifest.get(section)
        if isinstance(group, dict):
            for name, ver_spec in group.items():
                declared[str(name)] = str(ver_spec)
    lock_packages: dict[str, Any] = {}
    lock_path = base / "package-lock.json"
    if lock_path.is_file():
        lock_data = _read_json_object(lock_path)
        pkgs = lock_data.get("packages")
        if isinstance(pkgs, dict):
            lock_packages = pkgs

    resolved: list[tuple[str, str, str]] = []
    for name in sorted(declared):
        installed_pkg = base / "node_modules" / name / "package.json"
        if installed_pkg.is_file():
            meta = _read_json_object(installed_pkg)
        else:
            meta = lock_packages.get(f"node_modules/{name}") or {}
        version = str(meta.get("version") or declared[name])
        raw_license = meta.get("license")
        if isinstance(raw_license, dict):
            spdx = str(raw_license.get("type") or "").strip()
        else:
            spdx = str(raw_license or "").strip()
        resolved.append((name, version, spdx))
    return resolved


def check_npm(npm_dir: Path, policy: Policy, profile: str) -> list[Row]:
    """Scan an npm project directory against `policy` under `profile`."""
    rows: list[Row] = []
    for name, version, spdx in read_npm_packages(npm_dir):
        if not spdx:
            rows.append(
                Row(
                    name=name,
                    version=version,
                    license="UNKNOWN",
                    source="npm",
                    status="fail",
                    reason="no license field in npm package metadata",
                )
            )
            continue
        verdict = classify(spdx, policy, profile)
        reason = {
            "allow": "",
            "review": "needs a decision (maintainer review)",
            "deny": "on the deny list",
            "unknown": "not a license the scanner can read",
        }[verdict]
        rows.append(
            Row(
                name=name,
                version=version,
                license=spdx,
                source="npm",
                status=STATUS[verdict],
                reason=reason,
            )
        )
    return rows


# ---------------------------------------------------------------- the report


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def render_markdown(rows: Sequence[Row], profile: str) -> str:
    counts = {s: sum(r.status == s for r in rows) for s in STATUS.values()}
    lines = [
        f"# License report (profile: {profile})",
        "",
        ", ".join(f"{n} {s}" for s, n in sorted(counts.items())),
        "",
        "| package | version | license | source | status | note |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {_cell(r.name)} | {_cell(r.version)} | {_cell(r.license)} | "
            f"{r.source} | {r.status} | {_cell(r.reason)} |"
        )
    return "\n".join(lines) + "\n"


def render_json(rows: Sequence[Row], profile: str) -> str:
    return json.dumps(
        {
            "profile": profile,
            "packages": [
                {
                    "name": r.name,
                    "version": r.version,
                    "license": r.license,
                    "source": r.source,
                    "status": r.status,
                    "reason": r.reason,
                }
                for r in rows
            ],
        },
        indent=2,
    )


# ---------------------------------------------------------------- the command


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scan the licenses of the installed packages."
    )
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--python", help="interpreter of the environment")
    where.add_argument(
        "--path",
        action="append",
        type=Path,
        help="folder of installed packages",
    )
    parser.add_argument("--profile", choices=PROFILES, default="runtime")
    parser.add_argument(
        "--policy",
        type=Path,
        default=ROOT / "scripts" / "licenses" / "license-policy.toml",
    )
    parser.add_argument(
        "--exceptions",
        type=Path,
        default=ROOT / "scripts" / "licenses" / "license-exceptions.toml",
    )
    parser.add_argument(
        "--texts",
        type=Path,
        default=ROOT / "scripts" / "license-texts.toml",
        help="the known license texts",
    )
    parser.add_argument(
        "--previous", type=Path, help="JSON report of the last build"
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=ROOT / "scripts" / "licenses" / "license-baseline.toml",
        help="the pending packages with their dates",
    )
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="write the pending packages to the baseline file",
    )
    parser.add_argument(
        "--release",
        action="store_true",
        help="a release: a package that is still pending is a failure",
    )
    parser.add_argument(
        "--vendored",
        type=Path,
        help="list of the files inside the wheel: check them too",
    )
    parser.add_argument(
        "--only-vendored",
        action="store_true",
        help="check only the files inside the wheel, not an environment",
    )
    parser.add_argument(
        "--npm",
        action="append",
        type=Path,
        default=[],
        help="npm project folder holding package.json to scan",
    )
    parser.add_argument(
        "--root", type=Path, default=ROOT, help="folder that holds beanie/"
    )
    parser.add_argument("--report-md", type=Path)
    parser.add_argument("--report-json", type=Path)
    return parser


def main(
    argv: Sequence[str] | None = None, today: datetime.date | None = None
) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not (args.python or args.path or args.only_vendored or args.npm):
        parser.error("give --python, --path, --only-vendored or --npm")
    today = today or datetime.date.today()
    rows: list[Row] = []
    try:
        policy = load_policy(args.policy)
        exceptions = load_exceptions(args.exceptions, policy)
        previous = load_previous(args.previous) if args.previous else None
        baseline = load_baseline(args.baseline, policy.pending_days)
        if args.python or args.path:
            dists = (
                read_env(args.python) if args.python else read_dists(args.path)
            )
            rows += evaluate(
                dists,
                policy,
                exceptions,
                args.profile,
                today,
                previous,
                baseline,
                imported_names(args.root),
                load_texts(args.texts),
            )
            if args.write_baseline:
                write_baseline(
                    args.baseline, rows, baseline, today, policy.pending_days
                )
        if args.only_vendored or args.vendored:
            listed = load_vendored(
                args.vendored or ROOT / "third_party" / "vendored.json"
            )
            rows += check_vendored(args.root, listed, policy, args.profile)
        for npm_dir in args.npm:
            rows += check_npm(npm_dir, policy, args.profile)
    except (LicenseScanError, OSError, ValueError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    table = render_markdown(rows, args.profile)
    print(table)
    if args.report_md:
        args.report_md.write_text(table, encoding="utf-8")
    if args.report_json:
        args.report_json.write_text(
            render_json(rows, args.profile), encoding="utf-8"
        )
    failed = [r for r in rows if r.status == "fail"]
    warned = [r for r in rows if r.status == "warn"]
    pending = [r for r in rows if r.status == "pending"]
    for r in warned:
        print(f"warn: {r.name} {r.version} {r.license}: {r.reason}")
    for r in pending:
        print(f"pending: {r.name} {r.version} {r.license}: {r.reason}")
    for r in failed:
        print(f"fail: {r.name} {r.version} {r.license}: {r.reason}")
    print(
        f"{len(rows)} packages, {len(failed)} fail, {len(warned)} warn, "
        f"{len(pending)} pending"
    )
    if args.release and pending:
        print("release: a package is still pending, the text must be read")
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
