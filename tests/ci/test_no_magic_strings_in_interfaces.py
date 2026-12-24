"""Decision guard (Roman 2026-12-10): no magic strings or `*` patterns in public interfaces.

Public Python interfaces use enums, typed objects (`Name`, `Prefix`, `Mode`,
`Collections`, `Right`, `RunMode`, `NotebookMode`, `Keep`), and explicit lists;
strings appear only at wire/CLI/config edges with exact names.

Checks:
1. `tests/ci/public_signatures.json` has no `*` glob patterns or `kind:value`
   magic strings (allowing Python parameter-boundary `*`/`**` syntax,
   documented OAuth/cache defaults, and stored wire `StrEnum` `.value` members
   on `Right` and `Authority`).
2. `tests/ci/cli_surface.json` and live `beanie.executors.cli.cli` have no
   removed magic CLI options (`--grant`, `--rights-file`, `--notebook-direct`,
   `--allow`, `--deny`, `--except`, `--local-grant`), no `*` in option names,
   and no `*` or magic `kind:value` text in option defaults, `click.Choice`
   values, or help text (beyond explicit documented edge cases).
3. Active `docs/` pages (excluding historical `docs/project/changelog.md` and
   `docs/project/migrating-from-2x.md`) have no stale magic-string/glob
   examples (in prose, inline code, or fenced code blocks), removed
   `allow`/`deny` policy keys, old `history_ttl` non-ISO values,
   `notebook = true`/`false`, or `"local"` owner sentinels.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import click
import pytest

from beanie.auth import Authority
from beanie.executors.cli import cli
from beanie.platform.access import Right
from tests.support.process import REPOSITORY

CI_DIR = Path(__file__).parent
DOCS_DIR = REPOSITORY / "docs"
PUBLIC_SIGNATURES = CI_DIR / "public_signatures.json"
CLI_SURFACE = CI_DIR / "cli_surface.json"

EXCLUDED_DOCS = frozenset(
    {
        "project/changelog.md",
        "project/migrating-from-2x.md",
    }
)

# Derive stored wire names directly from the source-of-truth StrEnums
# (opaque database/CLI edge names, never glob-parsed).
ALLOWED_WIRE_ENUM_VALUES = frozenset(
    member.value
    for enum_cls in (Right, Authority)
    for member in enum_cls
    if ":" in member.value
)
ALLOWED_SIGNATURE_PATHS_FOR_WIRE_ENUMS = (
    ".beanie.platform.access.Right.members.",
    ".beanie.auth.Authority.members.",
)
ALLOWED_SIGNATURE_NON_MAGIC_COLON_VALUES: dict[str, frozenset[str]] = {
    ".beanie.auth.oauth.GitHub.signature": frozenset(
        {"read:user", "user:email"}
    ),
    ".beanie.cache.redis.RedisCache.signature": frozenset({"beanie:cache"}),
    ".beanie.cache.valkey.ValkeyCache.signature": frozenset({"beanie:cache"}),
}

# CLI options whose help text legitimately mentions an explicit wire edge token
# or uvicorn's proxy wildcard (help text only; defaults/names/choices never exempt).
ALLOWED_CLI_STAR_HELP = frozenset(
    {
        ("beanie mcp", "--forwarded-allow-ips"),
        ("beanie admin", "--forwarded-allow-ips"),
    }
)
ALLOWED_CLI_WIRE_EXAMPLES = frozenset(
    {
        ("beanie admin role create", "--right"),
        ("beanie admin role create", "--notebook-login"),
        ("beanie mcp role create", "--right"),
        ("beanie mcp role create", "--notebook-login"),
    }
)
ALLOWED_CLI_HELP_COLON_TOKENS: dict[tuple[str, str], frozenset[str]] = {
    ("beanie notebook-runner", "--listen"): frozenset({"host:port"}),
    ("beanie notebook-runner", "--allow-tag"): frozenset({"name:tag"}),
}

# Non-magic colon strings in docs code spans / fenced blocks (module:attr specs,
# container image tags, Redis namespaces, OAuth2 scopes, Litestar converters,
# embedder specs, HTMX events, SBOM purls).
ALLOWED_DOC_COLON_TOKENS = frozenset(
    {
        "app:app",
        "beanie-notebook:local",
        "beanie:cache",
        "admin:app",
        "host:port",
        "htmx:afterSettle",
        "module:Class",
        "module:app",
        "module:broker",
        "module:create_app",
        "name:tag",
        "namespace:hash-of-scope:key",
        "namespace:scope",
        "no-new-privileges:true",
        "openai:text-embedding-3-small",
        "product_id:str",
        "pypi:beanie-3",
        "read:user",
        "shop:product",
        "user:email",
    }
)

REMOVED_CLI_OPTIONS = frozenset(
    {
        "--grant",
        "--local-grant",
        "--rights-file",
        "--notebook-direct",
        "--allow",
        "--deny",
        "--except",
    }
)

QUOTED_LITERAL_RE = re.compile(r"'([^']*)'|\"([^\"]*)\"")
ENUM_REPR_RE = re.compile(r"<[A-Za-z0-9_.]+:\s*(?:'[^']*'|\"[^\"]*\")>")
URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"`<>)]+")

# Strip Python parameter-boundary `*` / `**` (`*,`, `*args`, `**kwargs`) only,
# never `*` inside quoted strings or default expressions.
PYTHON_PARAM_STAR_RE = re.compile(
    r"(?<=[(,])\s*\*{1,2}(?:[A-Za-z_][A-Za-z0-9_]*)?(?=\s*(?:[,):]|$))"
)

# Generalized kind:value magic strings (`post:read`, `orders:view`, `data:read`,
# `data:*:read`, `orders*:read`, `$tools:custom`, `$non_sensitive`).
MAGIC_COLON_RE = re.compile(
    r"\$non_sensitive\b"
    r"|(?<![A-Za-z0-9_./@:-])(?:\$?[a-z_][a-z0-9_*-]*|\*):[a-zA-Z_*][a-zA-Z0-9_*-]*(?::[a-zA-Z_*][a-zA-Z0-9_*-]*)*"
)

BACKTICK_SPAN_RE = re.compile(r"`([^`\n]+)`")
ALLOWED_BACKTICK_STARS = re.compile(
    r"^\*[a-zA-Z_][a-zA-Z0-9_]*$"
    r"|^system\.\*$"
    r"|\(\*"
    r"|\s\*\s"
    r"|\*\s*[a-zA-Z_]"
)
# Single '*' adjacent to word chars (catches `audit*`, `Order*`, `orders*:read`,
# `data:*:read`), ignoring Python '**' (2**15, **kwargs).
GLOB_WORD_STAR_RE = re.compile(
    r"[a-zA-Z0-9_:](?<!\*)\*(?!\*)|(?<!\*)\*(?!\*)[a-zA-Z0-9_:]"
)

DOCS_CHECKS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "magic colon/glob pattern",
        re.compile(
            r"\b(?:admin:manage|collection:action|pattern:right|orders\*:read)\b"
            r"|\$[a-z_]*\*:[a-z_]+"
            r"|\$non_sensitive\b"
        ),
        "Use typed Right/Mode/Collections enums and Name/Prefix matchers instead of magic strings.",
    ),
    (
        "removed magic CLI option",
        re.compile(
            r"(?<![a-zA-Z0-9_-])--(?:grant|local-grant|rights-file|notebook-direct|except|allow|deny)(?![a-zA-Z0-9_-])"
        ),
        "Use --mode/--collections/--select-name/--select-prefix/--exclude-name/--exclude-prefix/--right.",
    ),
    (
        "removed rights/admin symbol",
        re.compile(
            r"\b(?:AdminPanelUser|admin_user_for|Grants|is_superuser|Capability|mode_of|scopes_of|role_from|rights_of_mode)\b"
            r"|`Identity`|\bIdentity\("
        ),
        "Use Principal, AccessRole, Effective, Right, Mode, and Auth.is_administrator.",
    ),
    (
        "non-ISO or legacy history_ttl value",
        re.compile(
            r"history_ttl\s*[=:]\s*[\"']?(?:365d|90d|2555d|off|0\b)[\"']?"
        ),
        "Use ISO 8601 durations such as 'P365D' or 'forever' (Keep.FOREVER in Python).",
    ),
    (
        "legacy boolean notebook config or claim",
        re.compile(
            r"\bnotebook\s*=\s*(?:true|false|True|False)\b"
            r"|The old `true` means `local` and `false` means `off`"
        ),
        "Use NotebookMode values: 'off', 'local', or 'container'.",
    ),
    (
        "legacy 'local' owner sentinel",
        re.compile(r"\bowner\s*=\s*[\"']local[\"']"),
        "Use owner=None for local mode.",
    ),
    (
        "legacy wildcard claim in CLI docs",
        re.compile(r"wildcards allowed|may have wildcards"),
        "Use exact names (--collection / --exclude) and prefixes (--collection-prefix / --exclude-prefix).",
    ),
    (
        "legacy allow/deny/grant config key",
        re.compile(
            r"(?<![a-z_])(?:allow|deny|grant)\s*="
            r"|\ban allow list\b"
        ),
        "Use select_names, select_prefixes, exclude_names, and exclude_prefixes.",
    ),
)

POLICY_BACKTICK_RE = re.compile(r"`(?:allow|deny)`")


def _extract_quoted_literals(text: str) -> tuple[list[str], str]:
    """Return (quoted_contents, text_with_quotes_cleared)."""
    literals: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        val = match.group(1) if match.group(1) is not None else match.group(2)
        literals.append(val)
        return "''"

    return literals, QUOTED_LITERAL_RE.sub(_replace, text)


def _find_magic_colon_tokens(text: str) -> list[str]:
    """Find generalized `kind:value` or `$non_sensitive` tokens, ignoring URLs."""
    scrubbed = URL_RE.sub(" ", text)
    return [match.group(0) for match in MAGIC_COLON_RE.finditer(scrubbed)]


def _is_allowed_signature_wire_enum(path: str, token: str) -> bool:
    return (
        path.endswith(".value")
        and path.startswith(ALLOWED_SIGNATURE_PATHS_FOR_WIRE_ENUMS)
        and token in ALLOWED_WIRE_ENUM_VALUES
    )


def find_signature_violations(signatures: dict[str, Any]) -> list[str]:
    """Return violations of the no-magic-string / no-star rule in public signatures."""
    violations: list[str] = []

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                _walk(value, f"{path}.{key}")
            return
        if not isinstance(node, str):
            return

        # 1. Check quoted string literals inside signatures/values for `*`.
        literals, unquoted = _extract_quoted_literals(node)
        for literal in literals:
            if "*" in literal:
                if (
                    path == ".beanie.DocumentConfig.signature"
                    and literal == "^[^.$][^.]*$"
                ):
                    continue
                violations.append(
                    f"{path}: unexpected '*' in public signature literal {literal!r} ({node!r}). "
                    "Hint: use Name/Prefix matchers or explicit typed parameters, never glob '*'."
                )

        # 2. Check unquoted portion for `*` after stripping Python parameter-boundary syntax.
        if "*" in unquoted:
            stripped_params = PYTHON_PARAM_STAR_RE.sub("", unquoted)
            if "*" in stripped_params:
                violations.append(
                    f"{path}: unexpected '*' in public signature {node!r}. "
                    "Hint: use Name/Prefix matchers or explicit typed parameters, never glob '*'."
                )

        # 3. Check for kind:value magic strings (strip <Enum.MEMBER: '...'> reprs first).
        no_enum_reprs = ENUM_REPR_RE.sub("", node)
        allowed_sig_colons = ALLOWED_SIGNATURE_NON_MAGIC_COLON_VALUES.get(
            path, frozenset()
        )
        for token in _find_magic_colon_tokens(no_enum_reprs):
            if _is_allowed_signature_wire_enum(path, token):
                continue
            if token in allowed_sig_colons:
                continue
            violations.append(
                f"{path}: magic string {token!r} in {node!r}. "
                "Hint: public interfaces must use enums or typed objects, not magic strings."
            )

    _walk(signatures, "")
    return violations


def find_cli_surface_violations(surface: dict[str, Any]) -> list[str]:
    """Return violations if removed magic or '*' CLI options appear in cli_surface.json."""
    violations: list[str] = []
    for command_path, info in sorted(surface.items()):
        for param in info.get("parameters", []):
            for name in param.get("names", []):
                if name in REMOVED_CLI_OPTIONS:
                    violations.append(
                        f"{command_path}: removed magic option {name!r} in cli_surface.json. "
                        "Hint: use typed repeatable options (--select-name, --select-prefix, --exclude-name, --exclude-prefix, --right)."
                    )
                elif "*" in name:
                    violations.append(
                        f"{command_path}: unexpected '*' in CLI option name {name!r}. "
                        "Hint: use exact names and prefixes (--select-name, --select-prefix) instead of '*'."
                    )
    return violations


def find_cli_help_violations(root: click.Command) -> list[str]:
    """Return violations of magic strings or '*' in live Click CLI options/defaults/choices/help."""
    violations: list[str] = []

    def _walk(command: click.Command, path: str, ctx: click.Context) -> None:
        for param in command.params:
            opts = [*param.opts, *param.secondary_opts]
            help_text = getattr(param, "help", None) or ""
            default_repr = "" if param.default is None else repr(param.default)
            choices = (
                tuple(str(c) for c in param.type.choices)
                if isinstance(param.type, click.Choice)
                else ()
            )

            for opt in opts:
                if opt in REMOVED_CLI_OPTIONS:
                    violations.append(
                        f"{path} {opt}: removed magic CLI option. "
                        "Hint: use typed repeatable options (--select-name, --select-prefix, --exclude-name, --exclude-prefix, --right)."
                    )
                if "*" in opt:
                    violations.append(
                        f"{path} {opt}: unexpected '*' in CLI option name. "
                        "Hint: use exact names and prefixes (--select-name, --select-prefix)."
                    )

            # Default and Choice values never allow '*' or magic kind:value strings.
            if "*" in default_repr:
                violations.append(
                    f"{path} {opts}: unexpected '*' in CLI default {default_repr!r}. "
                    "Hint: use exact names and prefixes instead of '*' patterns."
                )
            for token in _find_magic_colon_tokens(default_repr):
                violations.append(
                    f"{path} {opts}: magic string {token!r} in CLI default {default_repr!r}. "
                    "Hint: use exact enum/option names, never magic kind:value strings."
                )

            for choice in choices:
                if "*" in choice:
                    violations.append(
                        f"{path} {opts}: unexpected '*' in click.Choice {choice!r}. "
                        "Hint: use exact names and prefixes instead of '*' patterns."
                    )
                for token in _find_magic_colon_tokens(choice):
                    violations.append(
                        f"{path} {opts}: magic string {token!r} in click.Choice {choice!r}. "
                        "Hint: use exact enum/option names, never magic kind:value strings."
                    )

            # Help text: allow only documented uvicorn '*' on --forwarded-allow-ips
            # (not glob word-stars) and documented wire/address examples.
            if "*" in help_text:
                allowed_proxy_star = any(
                    (path, opt) in ALLOWED_CLI_STAR_HELP for opt in opts
                ) and not GLOB_WORD_STAR_RE.search(help_text)
                if not allowed_proxy_star:
                    violations.append(
                        f"{path} {opts}: unexpected '*' in CLI help ({help_text!r}). "
                        "Hint: use exact names and prefixes instead of '*' patterns."
                    )

            for token in _find_magic_colon_tokens(help_text):
                if token in ALLOWED_WIRE_ENUM_VALUES and any(
                    (path, opt) in ALLOWED_CLI_WIRE_EXAMPLES for opt in opts
                ):
                    continue
                if any(
                    token in ALLOWED_CLI_HELP_COLON_TOKENS.get((path, opt), ())
                    for opt in opts
                ):
                    continue
                violations.append(
                    f"{path} {opts}: magic string {token!r} in CLI help. "
                    "Hint: use exact enum/option names, never magic kind:value strings."
                )

        if isinstance(command, click.Group):
            for name in sorted(command.list_commands(ctx)):
                child = command.get_command(ctx, name)
                assert child is not None
                _walk(
                    child,
                    f"{path} {name}",
                    click.Context(child, parent=ctx),
                )

    _walk(root, "beanie", click.Context(root))
    return violations


def _check_code_fragment(
    rel_path: str, line_no: int, fragment: str, violations: list[str]
) -> None:
    if GLOB_WORD_STAR_RE.search(
        fragment
    ) and not ALLOWED_BACKTICK_STARS.search(fragment):
        violations.append(
            f"{rel_path}:{line_no}: glob/star pattern in `{fragment}`. "
            "Hint: use Name/Prefix matchers or exact/prefix wording without '*'."
        )
    for token in _find_magic_colon_tokens(fragment):
        if (
            token in ALLOWED_WIRE_ENUM_VALUES
            or token in ALLOWED_DOC_COLON_TOKENS
        ):
            continue
        violations.append(
            f"{rel_path}:{line_no}: magic string {token!r} in `{fragment}`. "
            "Hint: use Right/Authority/Collections/Mode enums or Name/Prefix matchers."
        )


def check_doc_text(rel_path: str, text: str) -> list[str]:
    """Check one active markdown document for stale magic strings, stars, or old API names."""
    violations: list[str] = []
    in_fence = False
    for line_no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue

        for label, pattern, hint in DOCS_CHECKS:
            match = pattern.search(line)
            if match:
                violations.append(
                    f"{rel_path}:{line_no}: {label} ({match.group(0)!r}). Hint: {hint}"
                )

        if (
            not in_fence
            and POLICY_BACKTICK_RE.search(line)
            and "refused" not in line.lower()
        ):
            violations.append(
                f"{rel_path}:{line_no}: legacy allow/deny policy config key ({line.strip()!r}). "
                "Hint: Use select_names, select_prefixes, exclude_names, and exclude_prefixes."
            )

        if in_fence:
            _check_code_fragment(rel_path, line_no, line, violations)
        else:
            for match in BACKTICK_SPAN_RE.finditer(line):
                _check_code_fragment(
                    rel_path, line_no, match.group(1), violations
                )
    return violations


def find_docs_violations(docs_dir: Path) -> list[str]:
    """Scan all active docs pages (excluding historical changelog/migration records)."""
    violations: list[str] = []
    for path in sorted(docs_dir.rglob("*.md")):
        rel = path.relative_to(docs_dir).as_posix()
        if rel in EXCLUDED_DOCS:
            continue
        violations.extend(
            check_doc_text(rel, path.read_text(encoding="utf-8"))
        )
    return violations


# ------------------------------------------------------------ live repo checks


def test_public_signatures_have_no_magic_strings_or_stars() -> None:
    signatures = json.loads(PUBLIC_SIGNATURES.read_text(encoding="utf-8"))
    violations = find_signature_violations(signatures)
    assert not violations, "\n".join(violations)


def test_cli_surface_and_help_have_no_magic_strings_or_removed_options() -> (
    None
):
    surface = json.loads(CLI_SURFACE.read_text(encoding="utf-8"))
    violations = [
        *find_cli_surface_violations(surface),
        *find_cli_help_violations(cli),
    ]
    assert not violations, "\n".join(violations)


def test_active_docs_have_no_stale_magic_strings_or_patterns() -> None:
    violations = find_docs_violations(DOCS_DIR)
    assert not violations, "\n".join(violations)


# ----------------------------------------- unit & mutation checks for the guard


@pytest.mark.parametrize(
    "bad_sig, expected_fragment, expected_hint",
    [
        (
            {
                "beanie.foo": {
                    "kind": "function",
                    "signature": "(pattern: str = 'orders*') -> None",
                }
            },
            "unexpected '*'",
            "Name/Prefix",
        ),
        (
            {
                "beanie.foo": {
                    "kind": "function",
                    "signature": "(pattern: str = '*foo, *bar') -> None",
                }
            },
            "unexpected '*'",
            "Name/Prefix",
        ),
        (
            {
                "beanie.foo": {
                    "kind": "function",
                    "signature": "(pattern: str = 'a * b') -> None",
                }
            },
            "unexpected '*'",
            "Name/Prefix",
        ),
        (
            {
                "beanie.foo": {
                    "kind": "function",
                    "signature": "(x: int = 2*3) -> None",
                }
            },
            "unexpected '*'",
            "Name/Prefix",
        ),
        (
            {
                "beanie.foo": {
                    "kind": "function",
                    "signature": "(right: str = 'admin:manage') -> None",
                }
            },
            "admin:manage",
            "enums or typed objects",
        ),
        (
            {
                "beanie.foo": {
                    "kind": "function",
                    "signature": "(right: str = 'post:read') -> None",
                }
            },
            "post:read",
            "enums or typed objects",
        ),
        (
            {
                "beanie.foo": {
                    "kind": "function",
                    "signature": "(right: str = 'orders:view') -> None",
                }
            },
            "orders:view",
            "enums or typed objects",
        ),
        (
            {
                "beanie.foo": {
                    "kind": "function",
                    "signature": "(right: str = '$non_sensitive') -> None",
                }
            },
            "$non_sensitive",
            "enums or typed objects",
        ),
        (
            {
                "beanie.foo": {
                    "kind": "function",
                    "signature": "(right: str = '$tools:custom') -> None",
                }
            },
            "$tools:custom",
            "enums or typed objects",
        ),
        (
            {
                "beanie.flag": {"kind": "value", "extra": 123},
                "beanie.platform.access.Right": {
                    "kind": "enum",
                    "members": {
                        "NOTEBOOK": {
                            "kind": "member",
                            "signature": "(x: str = '$tools:notebook-direct') -> None",
                        }
                    },
                },
            },
            "$tools:notebook-direct",
            "enums or typed objects",
        ),
    ],
)
def test_signature_guard_rejects_magic_strings_and_stars(
    bad_sig: dict[str, Any], expected_fragment: str, expected_hint: str
) -> None:
    violations = find_signature_violations(bad_sig)
    assert len(violations) == 1
    assert expected_fragment in violations[0]
    assert "Hint:" in violations[0]
    assert expected_hint in violations[0]


def test_signature_guard_allows_python_star_syntax_and_known_wire_enums() -> (
    None
):
    valid = {
        "beanie.example": {
            "kind": "function",
            "signature": "(*args: str, strict: bool = True, **pymongo_kwargs: Any) -> None",
        },
        "beanie.kwonly": {
            "kind": "function",
            "signature": "(*, limit: int = 10) -> None",
        },
        "beanie.flag": {"kind": "value", "extra": 123},
        "beanie.platform.access.Right": {
            "kind": "enum",
            "members": {
                "NOTEBOOK": {
                    "kind": "member",
                    "value": "'$tools:notebook-direct'",
                }
            },
        },
    }
    assert find_signature_violations(valid) == []


@pytest.mark.parametrize("flag", sorted(REMOVED_CLI_OPTIONS))
def test_cli_surface_guard_rejects_removed_magic_options(flag: str) -> None:
    bad_surface = {
        "beanie admin role create": {
            "hidden": False,
            "parameters": [
                {"kind": "option", "names": [flag], "required": False}
            ],
        }
    }
    violations = find_cli_surface_violations(bad_surface)
    assert len(violations) == 1
    assert flag in violations[0]
    assert "--select-name" in violations[0]
    assert "--select-prefix" in violations[0]


def test_cli_surface_guard_rejects_star_in_option_name() -> None:
    bad_surface = {
        "beanie admin role create": {
            "hidden": False,
            "parameters": [
                {"kind": "option", "names": ["--match-*"], "required": False}
            ],
        }
    }
    violations = find_cli_surface_violations(bad_surface)
    assert len(violations) == 1
    assert "--match-*" in violations[0]
    assert "--select-name" in violations[0]


def test_cli_surface_guard_allows_non_glob_allow_options() -> None:
    valid_surface = {
        "beanie migrations run": {
            "hidden": False,
            "parameters": [
                {
                    "kind": "option",
                    "names": ["--allow-index-dropping"],
                    "required": False,
                }
            ],
        },
        "beanie mcp": {
            "hidden": False,
            "parameters": [
                {
                    "kind": "option",
                    "names": ["--forwarded-allow-ips"],
                    "required": False,
                }
            ],
        },
    }
    assert find_cli_surface_violations(valid_surface) == []


@pytest.mark.parametrize(
    "bad_line, expected_fragment, expected_hint",
    [
        ("Grant `orders*:read` to analysts.", "orders*:read", "Name/Prefix"),
        ("Use `post:read` or `data:read`.", "post:read", "Right/Authority"),
        ("Use `admin:manage` for admins.", "admin:manage", "Name/Prefix"),
        (
            "Run `beanie admin role create r --grant orders*:read`.",
            "--grant",
            "--select-name",
        ),
        (
            "Pass `--allow orders*` and `--deny audit*`.",
            "--allow",
            "--select-name",
        ),
        ("Pass `--rights-file roles.json`.", "--rights-file", "--select-name"),
        (
            "Use `AdminPanelUser` in embedded mode.",
            "AdminPanelUser",
            "Principal",
        ),
        ('history_ttl = "365d"', "history_ttl", "P365D"),
        ("notebook = true", "notebook = true", "NotebookMode"),
        ('owner = "local"', '"local"', "owner=None"),
        ("Excludes `audit*`.", "audit*", "Name/Prefix"),
        (
            "| `allow` | Only these collections are visible. |",
            "`allow`",
            "select_names",
        ),
        (
            "The server settings (`mode`, `allow`, `deny`) apply.",
            "`allow`",
            "select_names",
        ),
        ("```toml\nallow = ['orders*']\n```", "allow =", "select_names"),
        ("```python\ncheck('data:*:read')\n```", "data:*:read", "Name/Prefix"),
        (
            '```toml\ngrant = ["orders:view,query"]\n```',
            "orders:view",
            "Right/Authority",
        ),
    ],
)
def test_docs_guard_rejects_stale_magic_patterns(
    bad_line: str, expected_fragment: str, expected_hint: str
) -> None:
    violations = check_doc_text("batteries/sample.md", bad_line)
    assert violations, f"expected violation for {bad_line!r}"
    assert any(
        expected_fragment in v and "Hint:" in v and expected_hint in v
        for v in violations
    ), violations


def test_cli_help_guard_rejects_magic_choices_defaults_and_help() -> None:
    bad_cmd = click.Command(
        "bad",
        params=[
            click.Option(["--grant"], help="Legacy grant."),
            click.Option(["--match-*", "match_star"], help="Star option."),
            click.Option(
                ["--pattern"],
                default="orders*",
                type=click.Choice(["orders*", "post:read"]),
                help="Match orders* or notebook:use or account:link.",
            ),
            click.Option(
                ["--colon-default"],
                default="post:read",
                help="Colon default.",
            ),
        ],
    )
    bad_cli = click.Group("beanie", commands={"bad": bad_cmd})

    violations = find_cli_help_violations(bad_cli)
    assert any(
        "--grant: removed magic CLI option" in v and "--select-name" in v
        for v in violations
    )
    assert any(
        "--match-*: unexpected '*'" in v and "--select-name" in v
        for v in violations
    )
    assert any(
        "CLI default" in v
        and "'orders*'" in v
        and "exact names and prefixes" in v
        for v in violations
    )
    assert any(
        "CLI default" in v
        and "'post:read'" in v
        and "exact enum/option names" in v
        for v in violations
    )
    assert any(
        "click.Choice 'orders*'" in v and "exact names and prefixes" in v
        for v in violations
    )
    assert any(
        "click.Choice 'post:read'" in v and "exact enum/option names" in v
        for v in violations
    )
    assert any(
        "unexpected '*' in CLI help" in v and "exact names and prefixes" in v
        for v in violations
    )
    assert any(
        "notebook:use" in v and "exact enum/option names" in v
        for v in violations
    )
    assert any(
        "account:link" in v and "exact enum/option names" in v
        for v in violations
    )

    # --forwarded-allow-ips exemption is help-text only, never default or choices.
    bad_proxy_cli = click.Group(
        "beanie",
        commands={
            "mcp": click.Command(
                "mcp",
                params=[
                    click.Option(
                        ["--forwarded-allow-ips"],
                        default="*",
                        help="Trusted proxies or '*' for every one.",
                    )
                ],
            )
        },
    )

    proxy_violations = find_cli_help_violations(bad_proxy_cli)
    assert len(proxy_violations) == 1
    assert "CLI default" in proxy_violations[0]
    assert "exact names and prefixes" in proxy_violations[0]

    ok_create = click.Command(
        "create",
        params=[
            click.Option(
                ["--right"], help="Exact name, e.g. $tools:notebook-direct."
            )
        ],
    )
    ok_cli = click.Group(
        "beanie",
        commands={
            "admin": click.Group(
                "admin",
                commands={
                    "role": click.Group("role", commands={"create": ok_create})
                },
            )
        },
    )

    assert find_cli_help_violations(ok_cli) == []


def test_docs_guard_allows_python_powers_and_docker_tags() -> None:
    sample = (
        "Use `PasswordHasher(scrypt_n=2**15)` and `find(Counter.big == 2**70)`.\n"
        "Run `docker run --rm beanie-admin:3 admin user create root --role admin`.\n"
        "Exclude `system.*` collections.\n"
        "A role with the field `allow`, `deny` or `inherits` is refused.\n"
    )
    assert check_doc_text("batteries/sample.md", sample) == []


def test_docs_guard_excludes_historical_changelog(tmp_path: Path) -> None:
    (tmp_path / "project").mkdir(parents=True)
    (tmp_path / "project" / "changelog.md").write_text(
        "Removed `--grant orders*:read`, `AdminPanelUser`, and `allow`.\n",
        encoding="utf-8",
    )
    (tmp_path / "project" / "migrating-from-2x.md").write_text(
        "In 2.x there was no `AdminPanelUser`.\n",
        encoding="utf-8",
    )
    assert find_docs_violations(tmp_path) == []
