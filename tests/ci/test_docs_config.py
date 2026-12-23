"""Unit and contract tests for the Zensical documentation stack (BT-180).

Covers:
- `zensical.toml` parsing, theme, light/dark palette, Pydantic-grade features,
  Markdown extensions (including Mermaid fence), and `mkdocstrings` Python
  handler with resolvable `::: beanie...` targets.
- Exactly 7 top-level navigation tabs, non-empty groups, zero dead nav links,
  and zero orphan Markdown pages under `docs/`.
- `docs/_redirects` validity (removed/moved URLs such as `/articles/1.8.0/`,
  every redirect target resolving to an existing page under `docs/`).
- Complete removal of the legacy docs config, `docs/articles/1.8.0.md`, and all
  legacy references across `beanie/`, `scripts/`, `tests/`, `docs/`, and
  `.github/`.
- Deterministic `llms.txt` / `llms-full.txt` generation and CLI in
  `scripts/build_docs.py`.
- Multi-version deployment (`versions.json`, `<out>/<version>/`, `<out>/latest/`,
  stale-file cleanup, root redirect `index.html`, and CLI) in
  `scripts/deploy_version.py`.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from tests.support.process import REPOSITORY
from tests.support.process_state import loaded_script

pytestmark = pytest.mark.unit

ROOT = REPOSITORY
DOCS_DIR = ROOT / "docs"
ZENSICAL_CONFIG = ROOT / "zensical.toml"
BUILD_DOCS_SCRIPT = ROOT / "scripts" / "build_docs.py"
DEPLOY_VERSION_SCRIPT = ROOT / "scripts" / "deploy_version.py"

EXPECTED_TOP_TABS = [
    "Get Started",
    "ODM",
    "Platform",
    "Auth",
    "Frame & Charts",
    "Integrations",
    "API & Errors",
    "Project",
]

EXPECTED_ODM_GROUPS = [
    "Models & Schema",
    "CRUD & Queries",
    "Runtime & Lifecycle",
    "Performance",
]

EXPECTED_PLATFORM_GROUPS = [
    "Admin",
    "MCP",
    "Notebooks",
    "CLI & Introspection",
]

REQUIRED_THEME_FEATURES = frozenset(
    {
        "navigation.tabs",
        "navigation.tabs.sticky",
        "navigation.sections",
        "navigation.top",
        "toc.follow",
        "search.suggest",
        "search.highlight",
        "content.code.copy",
        "content.code.select",
        "content.code.annotate",
        "content.tabs.link",
    }
)

REQUIRED_MARKDOWN_EXTENSIONS = frozenset(
    {
        "admonition",
        "attr_list",
        "md_in_html",
        "pymdownx.details",
        "pymdownx.highlight",
        "pymdownx.inlinehilite",
        "pymdownx.snippets",
        "pymdownx.superfences",
        "pymdownx.tabbed",
    }
)

LEGACY_TOOL_HYPHEN = "pydoc" + "-markdown"
LEGACY_TOOL_UNDERSCORE = "pydoc" + "_markdown"
MKDOCSTRINGS_DIRECTIVE_RE = re.compile(
    r"^:::\s+([A-Za-z_][A-Za-z0-9_.]*)\s*$", re.MULTILINE
)


def _load_zensical_config() -> dict[str, Any]:
    assert ZENSICAL_CONFIG.is_file(), (
        f"missing {ZENSICAL_CONFIG}; expected native Zensical config at repo root"
    )
    return tomllib.loads(ZENSICAL_CONFIG.read_text(encoding="utf-8"))


def _flatten_extensions(raw: dict[str, Any]) -> dict[str, Any]:
    """Flatten nested TOML extension tables (e.g. `pymdownx.superfences`)."""
    flat: dict[str, Any] = {}
    for key, value in raw.items():
        if key == "pymdownx" and isinstance(value, dict):
            for sub_key, sub_val in value.items():
                flat[f"pymdownx.{sub_key}"] = sub_val
        else:
            flat[key] = value
    return flat


def _walk_nav_paths(nav: list[Any]) -> list[tuple[str, str]]:
    """Return `(title, rel_path)` pairs in depth-first nav order.

    Fails loudly on malformed nav entries rather than silently skipping them.
    """
    result: list[tuple[str, str]] = []
    for entry in nav:
        if isinstance(entry, str):
            result.append((entry, entry))
        elif isinstance(entry, dict):
            assert len(entry) == 1, (
                f"nav entry dict must have exactly 1 key, got {entry!r}"
            )
            title, target = next(iter(entry.items()))
            assert isinstance(title, str), (
                f"nav title must be str, got {title!r}"
            )
            if isinstance(target, str):
                result.append((title, target))
            elif isinstance(target, list):
                assert len(target) >= 1, (
                    f"nav group {title!r} must not be empty"
                )
                result.extend(_walk_nav_paths(target))
            else:
                pytest.fail(
                    f"malformed nav target for {title!r}: expected str or list, "
                    f"got {type(target).__name__}"
                )
        else:
            pytest.fail(
                f"malformed nav entry: expected str or dict, got {entry!r}"
            )
    return result


def _top_level_tab_map(nav: list[Any]) -> dict[str, Any]:
    tabs: dict[str, Any] = {}
    for entry in nav:
        assert isinstance(entry, dict), (
            f"each top-level nav item must be a table, got {entry!r}"
        )
        assert len(entry) == 1, (
            f"each top-level nav item must have one key, got {entry!r}"
        )
        title, children = next(iter(entry.items()))
        assert isinstance(children, list), (
            f"top-level tab {title!r} must contain a list of entries"
        )
        assert len(children) >= 1, f"top-level tab {title!r} must not be empty"
        tabs[str(title)] = children
    return tabs


def _section_titles(items: list[Any]) -> list[str]:
    titles: list[str] = []
    for entry in items:
        assert isinstance(entry, dict), f"expected section dict, got {entry!r}"
        assert len(entry) == 1, f"expected 1-key section dict, got {entry!r}"
        title, children = next(iter(entry.items()))
        assert isinstance(children, list), (
            f"section {title!r} must contain a list of pages"
        )
        assert len(children) >= 1, f"section {title!r} must not be empty"
        titles.append(str(title))
    return titles


def _resolve_dotted_target(dotted: str) -> object:
    """Resolve a `module[.symbol]` dotted path to verify it exists in beanie."""
    parts = dotted.split(".")
    for split_idx in range(len(parts), 0, -1):
        mod_name = ".".join(parts[:split_idx])
        try:
            obj: object = importlib.import_module(mod_name)
        except ModuleNotFoundError:
            continue
        for attr in parts[split_idx:]:
            assert hasattr(obj, attr), (
                f"mkdocstrings target {dotted!r}: module {mod_name!r} has no "
                f"attribute {attr!r}"
            )
            obj = getattr(obj, attr)
        return obj
    pytest.fail(f"mkdocstrings target {dotted!r} could not be imported")


def _redirect_target_exists(target: str) -> bool:
    stripped = target.strip("/")
    if not stripped:
        return (DOCS_DIR / "index.md").is_file()
    return (DOCS_DIR / f"{stripped}.md").is_file() or (
        DOCS_DIR / stripped / "index.md"
    ).is_file()


def test_zensical_config_defines_metadata_theme_and_palette() -> None:
    data = _load_zensical_config()
    project = data["project"]
    assert project["site_name"] == "Beanie Documentation"
    assert project["site_url"] == "https://docs.beanie.one/"
    assert str(project["repo_url"]).startswith("https://github.com/")
    assert project["docs_dir"] == "docs"
    site_dir_raw = project["site_dir"]
    assert site_dir_raw == "site"
    docs_resolved = (ROOT / project["docs_dir"]).resolve()
    site_resolved = (ROOT / site_dir_raw).resolve()
    assert site_resolved != docs_resolved
    assert not site_resolved.is_relative_to(docs_resolved), (
        f"site_dir {site_dir_raw!r} must not be inside docs_dir "
        f"{project['docs_dir']!r}"
    )
    assert not docs_resolved.is_relative_to(site_resolved), (
        f"docs_dir {project['docs_dir']!r} must not be inside site_dir "
        f"{site_dir_raw!r}"
    )
    assert "assets/color_scheme.css" in project["extra_css"]

    theme = project["theme"]
    assert theme["logo"] == "assets/logo.svg"
    assert theme["favicon"] == "assets/favicon.svg"

    palette = theme["palette"]
    assert isinstance(palette, list)
    assert len(palette) >= 2
    schemes = {item["scheme"]: item for item in palette}
    assert "default" in schemes, "light palette scheme 'default' missing"
    assert "slate" in schemes, "dark palette scheme 'slate' missing"
    for scheme_name in ("default", "slate"):
        toggle = schemes[scheme_name]["toggle"]
        assert toggle.get("icon"), f"{scheme_name} toggle icon missing"
        assert toggle.get("name"), f"{scheme_name} toggle name missing"


def test_zensical_config_enables_required_pydantic_grade_features() -> None:
    project = _load_zensical_config()["project"]
    features = set(project["theme"]["features"])
    missing = REQUIRED_THEME_FEATURES - features
    assert not missing, f"missing Zensical theme features: {sorted(missing)}"


def test_zensical_config_enables_required_markdown_extensions_and_mermaid() -> (
    None
):
    project = _load_zensical_config()["project"]
    extensions = _flatten_extensions(project["markdown_extensions"])
    missing = REQUIRED_MARKDOWN_EXTENSIONS - set(extensions)
    assert not missing, f"missing markdown extensions: {sorted(missing)}"

    tabbed = extensions["pymdownx.tabbed"]
    assert isinstance(tabbed, dict)
    assert tabbed.get("alternate_style") is True

    superfences = extensions["pymdownx.superfences"]
    assert isinstance(superfences, dict)
    custom_fences = superfences.get("custom_fences", [])
    mermaid_fences = [
        fence
        for fence in custom_fences
        if isinstance(fence, dict) and fence.get("name") == "mermaid"
    ]
    assert len(mermaid_fences) == 1, (
        "pymdownx.superfences must configure a mermaid custom fence"
    )
    assert mermaid_fences[0].get("class") == "mermaid"
    assert mermaid_fences[0].get("format")


def test_zensical_config_enables_mkdocstrings_python_handler_and_api_pages() -> (
    None
):
    project = _load_zensical_config()["project"]
    plugins = project["plugins"]
    mkdocstrings = plugins["mkdocstrings"]
    python_handler = mkdocstrings["handlers"]["python"]
    assert isinstance(python_handler, dict)
    paths = python_handler.get("paths")
    assert isinstance(paths, list)
    assert "." in paths, (
        f"mkdocstrings python handler paths must include '.', got {paths!r}"
    )

    tabs = _top_level_tab_map(project["nav"])
    api_entries = _walk_nav_paths(tabs["API & Errors"])
    api_doc_paths = [
        DOCS_DIR / rel_path
        for _, rel_path in api_entries
        if rel_path.startswith("api/")
    ]
    assert len(api_doc_paths) >= 4, (
        "API & Errors tab must include mkdocstrings API reference pages under "
        "docs/api/"
    )
    for page_path in api_doc_paths:
        assert page_path.is_file(), f"missing API page: {page_path}"
        content = page_path.read_text(encoding="utf-8")
        targets = MKDOCSTRINGS_DIRECTIVE_RE.findall(content)
        assert targets, (
            f"API reference page {page_path} must use mkdocstrings "
            "'::: beanie...' directive"
        )
        for target in targets:
            assert target == "beanie" or target.startswith("beanie."), (
                f"API directive in {page_path} must target beanie.*, got "
                f"{target!r}"
            )
            _resolve_dotted_target(target)


def test_zensical_nav_has_seven_tabs_zero_dead_links_and_zero_orphans() -> (
    None
):
    project = _load_zensical_config()["project"]
    nav = project["nav"]
    tabs = _top_level_tab_map(nav)
    assert list(tabs) == EXPECTED_TOP_TABS

    assert _section_titles(tabs["ODM"]) == EXPECTED_ODM_GROUPS
    assert tabs["Platform"][0] == {"Platform overview": "batteries/index.md"}
    assert _section_titles(tabs["Platform"][1:]) == EXPECTED_PLATFORM_GROUPS

    for tab_name, tab_items in tabs.items():
        tab_leaves = _walk_nav_paths(tab_items)
        assert len(tab_leaves) >= 1, f"tab {tab_name!r} has no pages"

    entries = _walk_nav_paths(nav)
    seen: set[str] = set()
    for title, rel_path in entries:
        assert title.strip(), f"empty nav title for {rel_path}"
        assert rel_path.endswith(".md"), f"nav target must be .md: {rel_path}"
        assert not rel_path.startswith("docs/"), (
            f"nav target must be relative to docs_dir: {rel_path}"
        )
        assert rel_path not in seen, f"duplicate nav target: {rel_path}"
        seen.add(rel_path)
        target = DOCS_DIR / rel_path
        assert target.is_file(), f"dead nav link: {rel_path} ({target})"

    actual_docs = {
        path.relative_to(DOCS_DIR).as_posix()
        for path in DOCS_DIR.rglob("*.md")
        if "build" not in path.relative_to(DOCS_DIR).parts
    }
    internal_maintainer_docs = {
        "project/development.md",
        "project/verifying.md",
        "project/publishing.md",
        "project/code-of-conduct.md",
    }
    leaked_internal = sorted(internal_maintainer_docs & seen)
    assert not leaked_internal, (
        f"internal/maintainer docs must stay out of zensical.toml nav: "
        f"{leaked_internal}"
    )
    orphans = sorted(actual_docs - seen - internal_maintainer_docs)
    assert not orphans, (
        f"orphan docs pages missing from zensical.toml nav: {orphans}"
    )


def test_docs_redirects_covers_removed_article_and_targets_existing_pages() -> (
    None
):
    redirects_file = DOCS_DIR / "_redirects"
    assert redirects_file.is_file(), f"missing {redirects_file}"
    rules: dict[str, str] = {}
    for line_no, raw in enumerate(
        redirects_file.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        assert len(parts) == 3, (
            f"docs/_redirects:{line_no} must have '<source> <target> <status>', "
            f"got {raw!r}"
        )
        source, target, status = parts
        assert source.startswith("/"), (
            f"docs/_redirects:{line_no} source must start with '/': {source!r}"
        )
        assert target.startswith("/"), (
            f"docs/_redirects:{line_no} target must start with '/': {target!r}"
        )
        assert status in {"301", "302", "307", "308"}, (
            f"docs/_redirects:{line_no} unexpected redirect status: {status!r}"
        )
        assert _redirect_target_exists(target), (
            f"docs/_redirects:{line_no} target {target!r} does not resolve to "
            "an existing page under docs/"
        )
        rules[source] = target

    assert "/articles/1.8.0/" in rules, (
        "docs/_redirects must redirect removed /articles/1.8.0/"
    )
    assert "/articles/1.8.0" in rules, (
        "docs/_redirects must redirect removed /articles/1.8.0"
    )


def test_legacy_docs_config_article_and_references_are_deleted() -> None:
    assert not (ROOT / f"{LEGACY_TOOL_HYPHEN}.yml").exists()
    assert not (DOCS_DIR / "articles" / "1.8.0.md").exists()

    pyproject = tomllib.loads(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    doc_reqs = [
        Requirement(spec)
        for spec in pyproject["project"]["optional-dependencies"]["doc"]
    ]
    by_name: dict[str, Requirement] = {
        str(canonicalize_name(req.name)): req for req in doc_reqs
    }
    assert LEGACY_TOOL_HYPHEN not in by_name
    assert "zensical" in by_name
    assert str(by_name["zensical"].specifier), (
        "zensical must have a lower bound"
    )
    assert "mkdocstrings" in by_name
    assert "python" in by_name["mkdocstrings"].extras
    assert str(by_name["mkdocstrings"].specifier), (
        "mkdocstrings[python] must have a lower bound"
    )

    scan_roots = (
        ROOT / "beanie",
        ROOT / "scripts",
        ROOT / "tests",
        ROOT / "docs",
        ROOT / ".github",
    )
    for folder in scan_roots:
        for path in sorted(folder.rglob("*")):
            if not path.is_file():
                continue
            if "build" in path.relative_to(ROOT).parts:
                continue
            if path.suffix not in {
                ".py",
                ".json",
                ".toml",
                ".yml",
                ".yaml",
                ".md",
            }:
                continue
            text = path.read_text(encoding="utf-8")
            assert LEGACY_TOOL_HYPHEN not in text, (
                f"stale {LEGACY_TOOL_HYPHEN} reference in {path}"
            )
            assert LEGACY_TOOL_UNDERSCORE not in text, (
                f"stale {LEGACY_TOOL_UNDERSCORE} reference in {path}"
            )


def test_build_docs_generates_deterministic_llms_files_and_cli(
    tmp_path: Path,
) -> None:
    with loaded_script("build_docs", BUILD_DOCS_SCRIPT) as build_docs:
        docs_dir = tmp_path / "docs"
        (docs_dir / "odm").mkdir(parents=True)
        (docs_dir / "index.md").write_text(
            "# Beanie\n\nAsynchronous Python ODM for MongoDB.\n\nMore details.\n",
            encoding="utf-8",
        )
        (docs_dir / "odm" / "quickstart.md").write_text(
            "# Quickstart\n\n```python\nx = 1\n```\n\n"
            "Define a Document and call init_beanie.\n\n"
            "Extra section body.\n",
            encoding="utf-8",
        )
        (docs_dir / "odm" / "empty.md").write_text(
            "# Heading Only\n", encoding="utf-8"
        )
        (docs_dir / "_redirects").write_text(
            "/old/ /new/ 301\n", encoding="utf-8"
        )
        nav = [
            {
                "Get Started": [
                    {"Overview": "index.md"},
                    {
                        "Guides": [
                            {"Quickstart": "odm/quickstart.md"},
                            {"Heading Only": "odm/empty.md"},
                        ]
                    },
                ]
            }
        ]
        site_dir = tmp_path / "nested" / "site"

        llms_path, llms_full_path = build_docs.generate_llms_files(
            docs_dir, site_dir, nav
        )
        assert llms_path == site_dir / "llms.txt"
        assert llms_full_path == site_dir / "llms-full.txt"
        assert llms_path.is_file()
        assert llms_full_path.is_file()

        llms_text = llms_path.read_text(encoding="utf-8")
        assert llms_text.startswith("# Beanie")
        assert "## Get Started" in llms_text
        assert "[Overview](index.md)" in llms_text
        assert "Asynchronous Python ODM for MongoDB." in llms_text
        assert "[Quickstart](odm/quickstart.md)" in llms_text
        assert "Define a Document and call init_beanie." in llms_text
        assert "- [Heading Only](odm/empty.md)\n" in llms_text
        # llms.txt is a structured index, not a dump of full-page body text.
        assert "More details." not in llms_text
        assert "Extra section body." not in llms_text

        full_text = llms_full_path.read_text(encoding="utf-8")
        assert "Asynchronous Python ODM for MongoDB." in full_text
        assert "More details." in full_text
        assert "Define a Document and call init_beanie." in full_text
        assert "Extra section body." in full_text
        assert full_text.index("Asynchronous Python ODM") < full_text.index(
            "Define a Document"
        )

        # Deterministic output across repeated runs.
        site_dir_2 = tmp_path / "site2"
        site_dir_2.mkdir()
        llms_path_2, llms_full_path_2 = build_docs.generate_llms_files(
            docs_dir, site_dir_2, nav
        )
        assert llms_path_2.read_text(encoding="utf-8") == llms_text
        assert llms_full_path_2.read_text(encoding="utf-8") == full_text

        # Missing nav target fails loudly.
        bad_nav = [{"Get Started": [{"Missing": "odm/does-not-exist.md"}]}]
        with pytest.raises(FileNotFoundError, match=r"does-not-exist\.md"):
            build_docs.generate_llms_files(docs_dir, site_dir, bad_nav)

        # Zensical build command targets zensical.toml directly in strict mode.
        cmd = build_docs.zensical_build_command(ZENSICAL_CONFIG)
        assert cmd == [
            "-m",
            "zensical",
            "build",
            "--clean",
            "--strict",
            "-f",
            str(ZENSICAL_CONFIG),
        ]

        # CLI main() runs end-to-end with --llms-only against a custom config.
        cfg_file = tmp_path / "zensical.toml"
        cfg_file.write_text(
            "[project]\n"
            'site_name = "Beanie Documentation"\n'
            'docs_dir = "docs"\n'
            'site_dir = "site_cli"\n'
            "nav = [\n"
            '  { "Get Started" = [\n'
            '    { "Overview" = "index.md" },\n'
            '    { "Guides" = [\n'
            '      { "Quickstart" = "odm/quickstart.md" },\n'
            '      { "Heading Only" = "odm/empty.md" },\n'
            "    ] },\n"
            "  ] },\n"
            "]\n",
            encoding="utf-8",
        )
        rc = build_docs.main(["--config", str(cfg_file), "--llms-only"])
        assert rc == 0
        assert (tmp_path / "site_cli" / "llms.txt").read_text(
            encoding="utf-8"
        ) == llms_text
        assert (tmp_path / "site_cli" / "llms-full.txt").read_text(
            encoding="utf-8"
        ) == full_text

        # Full build_site() runs the builder command (default llms_only=False)
        # and copies hosting files.
        built_dir = build_docs.build_site(
            cfg_file,
            build_cmd=[
                sys.executable,
                "-c",
                "from pathlib import Path; Path('site_cli').mkdir(exist_ok=True)",
            ],
        )
        assert built_dir == (tmp_path / "site_cli").resolve()
        assert (built_dir / "_redirects").read_text(
            encoding="utf-8"
        ) == "/old/ /new/ 301\n"
        assert not (built_dir / "CNAME").exists()

        # Failing build command raises CalledProcessError.
        with pytest.raises(subprocess.CalledProcessError):
            build_docs.build_site(
                cfg_file,
                build_cmd=[sys.executable, "-c", "raise SystemExit(1)"],
            )


def test_build_docs_generates_llms_files_for_real_zensical_nav(
    tmp_path: Path,
) -> None:
    project = _load_zensical_config()["project"]
    nav = project["nav"]
    with loaded_script("build_docs", BUILD_DOCS_SCRIPT) as build_docs:
        llms_path, llms_full_path = build_docs.generate_llms_files(
            DOCS_DIR, tmp_path, nav
        )
        llms_text = llms_path.read_text(encoding="utf-8")
        full_text = llms_full_path.read_text(encoding="utf-8")
        for tab in EXPECTED_TOP_TABS:
            assert f"## {tab}" in llms_text, (
                f"tab {tab!r} missing from llms.txt"
            )
        for title, rel_path in _walk_nav_paths(nav):
            assert f"[{title}]({rel_path})" in llms_text, (
                f"[{title}]({rel_path}) missing from llms.txt"
            )
        assert len(full_text) > len(llms_text)


def test_deploy_version_manages_versions_json_latest_redirect_and_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert DEPLOY_VERSION_SCRIPT.is_file(), f"missing {DEPLOY_VERSION_SCRIPT}"
    with loaded_script("deploy_version", DEPLOY_VERSION_SCRIPT) as deploy:
        out_dir = tmp_path / "nested" / "gh-pages"
        site_v2 = tmp_path / "site_v2"
        site_v2.mkdir()
        (site_v2 / "index.html").write_text(
            "<h1>Beanie 2.2</h1>", encoding="utf-8"
        )

        site_v3 = tmp_path / "site_v3"
        site_v3.mkdir()
        (site_v3 / "index.html").write_text(
            "<h1>Beanie 3.0</h1>", encoding="utf-8"
        )
        (site_v3 / "llms.txt").write_text("# Beanie 3.0\n", encoding="utf-8")
        (site_v3 / "stale.html").write_text("old page", encoding="utf-8")

        versions_file = deploy.deploy_version(
            source_dir=site_v2,
            output_dir=out_dir,
            version="2.2",
            title="2.2 (Apache-2.0)",
            aliases=["v2"],
        )
        assert versions_file == out_dir / "versions.json"
        rc_v3 = deploy.main(
            [
                "--source",
                str(site_v3),
                "--output",
                str(out_dir),
                "--version",
                "3.0",
                "--title",
                "3.0 (BSL-1.1)",
                "--alias",
                "latest",
            ]
        )
        assert rc_v3 == 0

        # Both version folders exist without clobbering older versions.
        assert (out_dir / "2.2" / "index.html").read_text(
            encoding="utf-8"
        ) == "<h1>Beanie 2.2</h1>"
        assert (out_dir / "3.0" / "index.html").read_text(
            encoding="utf-8"
        ) == "<h1>Beanie 3.0</h1>"
        assert (out_dir / "latest" / "index.html").read_text(
            encoding="utf-8"
        ) == "<h1>Beanie 3.0</h1>"
        assert (out_dir / "latest" / "llms.txt").read_text(
            encoding="utf-8"
        ) == "# Beanie 3.0\n"
        assert (out_dir / "3.0" / "stale.html").is_file()
        assert (out_dir / "latest" / "stale.html").is_file()

        versions = json.loads(
            (out_dir / "versions.json").read_text(encoding="utf-8")
        )
        assert versions == [
            {
                "version": "3.0",
                "title": "3.0 (BSL-1.1)",
                "aliases": ["latest"],
            },
            {
                "version": "2.2",
                "title": "2.2 (Apache-2.0)",
                "aliases": ["v2"],
            },
        ]

        root_index = (out_dir / "index.html").read_text(encoding="utf-8")
        assert 'http-equiv="refresh"' in root_index
        assert "latest/" in root_index

        # Re-deploying 3.0 updates BOTH 3.0/ and latest/, removes stale files,
        # and preserves 2.2 without duplicating versions.json entries.
        (site_v3 / "index.html").write_text(
            "<h1>Beanie 3.0 updated</h1>", encoding="utf-8"
        )
        (site_v3 / "stale.html").unlink()
        deploy.deploy_version(
            source_dir=site_v3,
            output_dir=out_dir,
            version="3.0",
            title="3.0 (BSL-1.1)",
            aliases=["latest"],
        )
        assert (out_dir / "3.0" / "index.html").read_text(
            encoding="utf-8"
        ) == "<h1>Beanie 3.0 updated</h1>"
        assert (out_dir / "latest" / "index.html").read_text(
            encoding="utf-8"
        ) == "<h1>Beanie 3.0 updated</h1>"
        assert not (out_dir / "3.0" / "stale.html").exists()
        assert not (out_dir / "latest" / "stale.html").exists()
        assert (out_dir / "2.2" / "index.html").read_text(
            encoding="utf-8"
        ) == "<h1>Beanie 2.2</h1>"
        versions_after = json.loads(
            (out_dir / "versions.json").read_text(encoding="utf-8")
        )
        assert len(versions_after) == 2

        # Promoting 3.1 to latest moves the 'latest' alias off 3.0.
        site_v31 = tmp_path / "site_v31"
        site_v31.mkdir()
        (site_v31 / "index.html").write_text(
            "<h1>Beanie 3.1</h1>", encoding="utf-8"
        )
        deploy.deploy_version(
            source_dir=site_v31,
            output_dir=out_dir,
            version="3.1",
            title="3.1 (BSL-1.1)",
            aliases=["latest"],
        )
        versions_v31 = json.loads(
            (out_dir / "versions.json").read_text(encoding="utf-8")
        )
        by_ver = {row["version"]: row for row in versions_v31}
        assert by_ver["3.1"]["aliases"] == ["latest"]
        assert by_ver["3.0"]["aliases"] == []
        assert by_ver["2.2"]["aliases"] == ["v2"]
        assert (out_dir / "latest" / "index.html").read_text(
            encoding="utf-8"
        ) == "<h1>Beanie 3.1</h1>"

        # Invalid source fails loudly with specific path + hint.
        missing_source = tmp_path / "no-such-site"
        with pytest.raises(deploy.DeployVersionError) as missing_exc:
            deploy.deploy_version(
                source_dir=missing_source,
                output_dir=out_dir,
                version="3.2",
                title="3.2 (BSL-1.1)",
                aliases=[],
            )
        missing_msg = str(missing_exc.value)
        assert str(missing_source) in missing_msg
        assert "hint" in missing_msg.lower()

        # Invalid / traversal version fails loudly with value + hint.
        for bad_ver in ("../escape", "3..0", "a/b"):
            with pytest.raises(deploy.DeployVersionError) as bad_ver_exc:
                deploy.deploy_version(
                    source_dir=site_v31,
                    output_dir=out_dir,
                    version=bad_ver,
                    title="bad",
                    aliases=[],
                )
            bad_ver_msg = str(bad_ver_exc.value)
            assert bad_ver in bad_ver_msg
            assert "version" in bad_ver_msg.lower()
            assert "hint" in bad_ver_msg.lower()

        # Missing required CLI flags fail with SystemExit(2).
        full_args = [
            ("--source", str(site_v31)),
            ("--output", str(out_dir)),
            ("--version", "3.2"),
            ("--title", "3.2 (BSL-1.1)"),
        ]
        for omit_idx in range(len(full_args)):
            partial = [
                tok
                for idx, pair in enumerate(full_args)
                if idx != omit_idx
                for tok in pair
            ]
            with pytest.raises(SystemExit) as sys_exc:
                deploy.main(partial)
            assert sys_exc.value.code == 2

        # Invalid / traversal alias fails loudly with value + hint.
        for bad_alias in ("../bad", ""):
            with pytest.raises(deploy.DeployVersionError) as bad_alias_exc:
                deploy.deploy_version(
                    source_dir=site_v31,
                    output_dir=out_dir,
                    version="3.2",
                    title="3.2 (BSL-1.1)",
                    aliases=[bad_alias],
                )
            bad_alias_msg = str(bad_alias_exc.value)
            assert "alias" in bad_alias_msg.lower()
            assert "hint" in bad_alias_msg.lower()
            if bad_alias:
                assert bad_alias in bad_alias_msg

        # CLI returns exit code 2 and prints error with hint on bad input.
        capsys.readouterr()
        rc_err = deploy.main(
            [
                "--source",
                str(missing_source),
                "--output",
                str(out_dir),
                "--version",
                "3.2",
                "--title",
                "3.2 (BSL-1.1)",
            ]
        )
        assert rc_err == 2
        err_out = capsys.readouterr().err
        assert str(missing_source) in err_out
        assert "hint" in err_out.lower()

        # Malformed versions.json fails loudly with a hint.
        bad_out = tmp_path / "bad_out"
        bad_out.mkdir()
        (bad_out / "versions.json").write_text(
            '{"not": "list"}', encoding="utf-8"
        )
        with pytest.raises(deploy.DeployVersionError) as bad_manifest_exc:
            deploy.deploy_version(
                source_dir=site_v31,
                output_dir=bad_out,
                version="3.2",
                title="3.2 (BSL-1.1)",
                aliases=[],
            )
        bad_manifest_msg = str(bad_manifest_exc.value)
        assert "versions.json" in bad_manifest_msg
        assert "hint" in bad_manifest_msg.lower()


def test_zensical_site_dir_is_outside_docs_gitignored_and_synced(
    tmp_path: Path,
) -> None:
    project = _load_zensical_config()["project"]
    site_dir_raw = str(project["site_dir"])
    docs_dir_raw = str(project["docs_dir"])
    assert site_dir_raw == "site"

    docs_resolved = (ROOT / docs_dir_raw).resolve()
    site_resolved = (ROOT / site_dir_raw).resolve()
    assert site_resolved != docs_resolved
    assert not site_resolved.is_relative_to(docs_resolved)
    assert not docs_resolved.is_relative_to(site_resolved)

    ignore_check = subprocess.run(
        ["git", "check-ignore", "-q", site_dir_raw],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ignore_check.returncode == 0, (
        f"site_dir {site_dir_raw!r} must be gitignored"
    )

    tracked_check = subprocess.run(
        ["git", "ls-files", site_dir_raw],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert tracked_check.stdout.strip() == "", (
        f"generated site files must not be tracked in git: "
        f"{tracked_check.stdout.strip()}"
    )

    publish_workflow = (
        ROOT / ".github" / "workflows" / "github-actions-publish-docs.yml"
    ).read_text(encoding="utf-8")
    assert "docs/build/site" not in publish_workflow
    assert f"path: {site_dir_raw}" in publish_workflow

    dev_doc = (DOCS_DIR / "project" / "development.md").read_text(
        encoding="utf-8"
    )
    assert "docs/build/site" not in dev_doc
    assert f"{site_dir_raw}/index.html" in dev_doc

    # scripts/build_docs.py default site_dir fallback matches zensical.toml.
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "index.md").write_text(
        "# Home\n\nIntro paragraph.\n", encoding="utf-8"
    )
    minimal_cfg = tmp_path / "zensical.toml"
    minimal_cfg.write_text(
        '[project]\nsite_name = "Test"\ndocs_dir = "docs"\n'
        'nav = [{ "Get Started" = [{ "Overview" = "index.md" }] }]\n',
        encoding="utf-8",
    )
    with loaded_script("build_docs", BUILD_DOCS_SCRIPT) as build_docs:
        built_dir = build_docs.build_site(minimal_cfg, llms_only=True)
        assert built_dir == (tmp_path / site_dir_raw).resolve()
        assert (built_dir / "llms.txt").is_file()
        assert (built_dir / "llms-full.txt").is_file()


def test_zensical_real_build_gate_succeeds_without_warnings_or_errors() -> (
    None
):
    if importlib.util.find_spec("zensical") is None:
        pytest.skip(
            "zensical is not installed; install with pip install -e '.[doc]'"
        )

    project = _load_zensical_config()["project"]
    site_dir_raw = str(project["site_dir"])
    docs_resolved = (ROOT / str(project["docs_dir"])).resolve()
    site_resolved = (ROOT / site_dir_raw).resolve()
    safe_to_clean = (
        site_resolved != docs_resolved
        and not site_resolved.is_relative_to(docs_resolved)
        and not docs_resolved.is_relative_to(site_resolved)
    )

    try:
        with loaded_script("build_docs", BUILD_DOCS_SCRIPT) as build_docs:
            cmd = [
                sys.executable,
                *build_docs.zensical_build_command(ZENSICAL_CONFIG),
            ]
            proc = subprocess.run(
                cmd,
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            combined = f"{proc.stdout}\n{proc.stderr}"
            assert proc.returncode == 0, (
                f"zensical build failed (exit {proc.returncode}):\n{combined}"
            )
            assert "Warning:" not in combined, (
                f"zensical build emitted warnings:\n{combined}"
            )
            assert "Error:" not in combined, (
                f"zensical build emitted errors:\n{combined}"
            )

            index_html = site_resolved / "index.html"
            assert index_html.is_file(), f"missing built {index_html}"
            assert "Beanie Documentation" in index_html.read_text(
                encoding="utf-8"
            )

            for asset_rel in (
                "assets/logo.svg",
                "assets/favicon.svg",
                "assets/color_scheme.css",
            ):
                assert (site_resolved / asset_rel).is_file(), (
                    f"missing built asset {asset_rel}"
                )

            for api_slug in ("document", "queries", "fields", "init"):
                api_html_path = site_resolved / "api" / api_slug / "index.html"
                assert api_html_path.is_file(), (
                    f"missing built API page {api_html_path}"
                )
                api_html = api_html_path.read_text(encoding="utf-8")
                assert "::: beanie." not in api_html, (
                    f"unrendered mkdocstrings directive in {api_html_path}"
                )

            rc = build_docs.main(
                ["--config", str(ZENSICAL_CONFIG), "--llms-only"]
            )
            assert rc == 0
            assert (site_resolved / "llms.txt").is_file()
            assert (site_resolved / "llms-full.txt").is_file()

            status_proc = subprocess.run(
                ["git", "status", "--porcelain", "--", site_dir_raw, ".cache"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            assert status_proc.stdout.strip() == "", (
                f"build outputs leaked into git status:\n{status_proc.stdout}"
            )
    finally:
        if safe_to_clean and site_resolved.exists():
            shutil.rmtree(site_resolved)
        cache_dir = ROOT / ".cache"
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
