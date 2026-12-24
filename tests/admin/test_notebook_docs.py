"""Contract tests for notebook documentation pages, SVG diagrams, code-backed numbers, and large-team sizing."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import click
import pytest

from beanie.exceptions import ContainerError
from beanie.executors._config import read_config
from beanie.executors._notebook_runner import (
    CONFIG_SPEC,
    LEASE_SECONDS,
    notebook_runner_command,
)
from beanie.notebook import _right as right
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.limits import DEFAULTS, Limits
from beanie.notebook._container.relay import SUMMARY_SECONDS
from beanie.notebook._container.runner import EVENT_QUEUE
from beanie.notebook._container.sessions import (
    RunnerConfig,
    SessionTable,
)
from beanie.platform.admin._notebook_container import WATCH_SECONDS
from tests.support.contrast import contrast
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

ROOT = REPOSITORY
DOCS = ROOT / "docs"
BATTERIES = DOCS / "batteries"
ASSETS_DIR = DOCS / "assets"
SETUP_PAGE = "admin-notebook-container.md"
SVG = "{http://www.w3.org/2000/svg}"
IMAGE = "registry.example/beanie-notebook@sha256:" + "9" * 64


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _page(name: str) -> str:
    return _read_text(BATTERIES / name)


def _flat(text: str) -> str:
    lines = [re.sub(r"^>\s*", "", line) for line in text.splitlines()]
    return " ".join(" ".join(lines).split())


def _sections(text: str) -> dict[str, str]:
    parts = re.split(r"^## (.+)$", text, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _is_linked(name: str) -> bool:
    listing = _read_text(ROOT / "zensical.toml")
    return name in _page(SETUP_PAGE) and f"batteries/{name}" in listing


def _svg_text(name: str) -> str:
    return _read_text(ASSETS_DIR / name)


def _svg_tree(name: str) -> ET.Element:
    return ET.fromstring(_svg_text(name))


def _picture_words(name: str) -> str:
    return _flat(
        " ".join(
            " ".join(t.itertext()) for t in _svg_tree(name).iter(f"{SVG}text")
        )
    )


# -------------------------------------------- security & container docs


SECURITY = _page("admin-notebook-security.md")
NOTEBOOK = _page("admin-notebook.md")
CONTAINER = _page("admin-notebook-container.md")
IMAGE_DOC = _page("admin-notebook-image.md")

SECURITY_ITEMS = [
    "**What it is.**",
    "**What it reads.**",
    "**What it ignores.**",
    "**What is logged and what is not.**",
    "**The boundary.**",
    "**Local and container.**",
    "**What the core does and does not do.**",
    "**Against a database without models (db mode).**",
    "**Who should get it.**",
    "**What it does not change.**",
    "**How to give it.**",
]

REVIEW_FACTS = [
    "three old read-only ones",
    "`system.js`, `system.indexes`, `system.namespaces`",
    "30 seconds",
    "stopping a running container within a few seconds",
    "`timeoutMS`",
    "Intentional re-encoding",
    "Passwords of 4+ characters",
    "64,000 characters",
    "`from beanie import agg`",
    "`/proc/<pid>/environ`",
    "mode 0700",
    "HMAC",
    "may run on until the limit of the server",
    "the login is readable by the cell",
    "base64, hex, reversed, uppercase",
    "forge its own `cell.done`",
    "at least 4",
    "20 new connections in a second",
    "10 minutes",
    "`--right $tools:notebook-direct`",
    "silently takes the right away",
    "secondary",
    "`javascriptEnabled`",
    "`defaultMaxTimeMS`",
    "1000 events",
]

IMAGE_FACTS = [
    "BEANIE_NOTEBOOK_MODELS",
    'notebook_image = "own"',
    "is not a guarantee that the behaviour is the same",
    "another default value, or another constraint, passes the check",
    "the image has a model that the admin does not have",
    "update the notebook image so that both are of the same version",
    "Your hooks are live",
    "same process",
    "The import starts after the login reached the worker",
    "did not finish importing in 60 seconds",
    "(SystemExit)",
    "two different classes are called",
    "a time series or a view",
    "shown only to the person whose notebook it is",
    "An image that can lie is dishonest",
]


def test_the_first_section_of_the_security_page_is_what_this_right_gives() -> (
    None
):
    headings = re.findall(r"^## (.+)$", SECURITY, re.MULTILINE)
    assert headings[0] == "What this right gives"


def test_the_security_page_holds_the_words_of_the_form_character_for_character() -> (
    None
):
    assert right.WARNING in _flat(SECURITY)


@pytest.mark.parametrize("marker", SECURITY_ITEMS)
def test_each_of_the_eleven_items_is_on_the_security_page(
    marker: str,
) -> None:
    assert marker in SECURITY


def test_the_security_items_come_in_order() -> None:
    positions = [SECURITY.index(m) for m in SECURITY_ITEMS]
    assert positions == sorted(positions)


@pytest.mark.parametrize("fact", REVIEW_FACTS)
def test_the_facts_of_the_reviews_are_on_the_pages(fact: str) -> None:
    assert fact in _flat(SECURITY + NOTEBOOK + CONTAINER), fact


def test_no_page_still_describes_the_channel_notebook() -> None:
    for text in (SECURITY, NOTEBOOK, CONTAINER):
        for stale in (
            "nb.find",
            "notebook_data",
            "/_notebook/data",
            "Show all sensitive and open",
            "reads data by asking the panel",
        ):
            assert stale not in text, stale


def test_the_pages_promise_no_more_than_the_code_does() -> None:
    text = _flat(SECURITY + NOTEBOOK + CONTAINER)
    assert "`agg` (`beanie.agg`)" not in text
    assert "user name and password in plain form" not in text
    assert "exactly four" not in text
    assert "maxTimeMS" not in text
    assert "within about 5 seconds" not in text


def test_no_page_keeps_a_working_note() -> None:
    for text in (SECURITY, NOTEBOOK, CONTAINER, IMAGE_DOC):
        assert "TODO" not in text
        assert "Confirm the text" not in text


def test_the_pages_say_the_local_kind_is_not_a_sandbox() -> None:
    assert "not a sandbox" in NOTEBOOK
    assert "start error" in NOTEBOOK


@pytest.mark.parametrize("fact", IMAGE_FACTS)
def test_the_image_page_says_what_the_code_does(fact: str) -> None:
    assert fact in _flat(IMAGE_DOC), fact


def test_the_image_page_names_the_tools_of_the_build() -> None:
    for word in (
        "beanie notebook image describe",
        "beanie notebook image check",
        "--expect",
    ):
        assert word in IMAGE_DOC, word
    assert "notebook-image" not in IMAGE_DOC


# ---------------------------------------------- numbers backed by code


RUNS_FLAT = _flat(_page("admin-notebook-how-it-runs.md"))
TEAMS_FLAT = _flat(_page("admin-notebook-large-teams.md"))
IDLE_MINUTES = f"{DEFAULTS.idle_seconds / 60:g} minutes"
ENGINE_SECONDS = RunnerConfig(runner_id="x", images={}).engine_seconds

FROM_THE_CODE = [
    (RUNS_FLAT, f"every {WATCH_SECONDS:g} seconds"),
    (RUNS_FLAT, f"for {LEASE_SECONDS:g} seconds"),
    (RUNS_FLAT, f"at most {DEFAULTS.cell_seconds:g} seconds"),
    (RUNS_FLAT, f"After {IDLE_MINUTES} without use"),
    (TEAMS_FLAT, f"({DEFAULTS.per_person} by default"),
    (TEAMS_FLAT, f"({DEFAULTS.idle_seconds:g} by default"),
    (TEAMS_FLAT, f"({DEFAULTS.age_seconds:g} by default"),
    (TEAMS_FLAT, f"that is {DEFAULTS.age_seconds / 3600:g} hours"),
    (TEAMS_FLAT, f"({DEFAULTS.cell_seconds:g} by default"),
    (TEAMS_FLAT, f"up to {EVENT_QUEUE} events"),
    (TEAMS_FLAT, f"longer than {ENGINE_SECONDS:g} seconds"),
    (_picture_words("notebook-chain.svg"), f"lease every {WATCH_SECONDS:g} s"),
    (
        _picture_words("notebook-lifecycle.svg"),
        f"limit {DEFAULTS.cell_seconds:g} s",
    ),
    (_picture_words("notebook-lifecycle.svg"), f"{IDLE_MINUTES}: the"),
    (
        _picture_words("notebook-lifecycle.svg"),
        f"for {LEASE_SECONDS:g} s",
    ),
]

DECIDED_LIMITS = [
    (RUNS_FLAT, "5 cores in the container"),
    (RUNS_FLAT, "200 documents"),
    (_picture_words("notebook-per-person.svg"), "5 cores, memory, CPU"),
    (_picture_words("notebook-per-person.svg"), "200 documents"),
]


@pytest.mark.parametrize(
    "text,phrase",
    FROM_THE_CODE,
    ids=[phrase for _, phrase in FROM_THE_CODE],
)
def test_the_number_in_the_text_is_the_number_of_the_code(
    text: str, phrase: str
) -> None:
    assert phrase in text


def test_the_relay_log_period_is_the_one_second_the_text_says() -> None:
    assert pytest.approx(1.0) == SUMMARY_SECONDS
    assert "one summary line a second" in TEAMS_FLAT


@pytest.mark.parametrize(
    "text,phrase",
    DECIDED_LIMITS,
    ids=[phrase for _, phrase in DECIDED_LIMITS],
)
def test_the_decided_limits_stand_in_text_and_diagrams(
    text: str, phrase: str
) -> None:
    assert phrase in text


def test_both_containers_of_the_picture_show_the_decided_limits() -> None:
    text = _picture_words("notebook-per-person.svg")
    assert text.count("5 cores, memory, CPU") == 2
    assert text.count("200 documents") == 2


# ----------------------------------------------------------- SVG diagrams


HOW_IT_RUNS_NAME = "admin-notebook-how-it-runs.md"
HOW_IT_RUNS = _page(HOW_IT_RUNS_NAME)
HOW_IT_RUNS_SECTIONS = _sections(HOW_IT_RUNS)

FIGURES = {
    "notebook-chain.svg": [
        "browser",
        "panel",
        "runner",
        "container engine",
        "kernel container",
        "relay",
        "database",
        "runner token",
        "gateway token",
        "read-only login",
    ],
    "notebook-lifecycle.svg": [
        "create",
        "open",
        "run a cell",
        "idle",
        "sign out",
        "panel restarts",
        "stays",
        "is lost",
    ],
    "notebook-per-person.svg": [
        "supervisor",
        "worker",
        "never shared",
        "person",
    ],
    "notebook-data-path.svg": [
        "relay",
        "database",
        "login",
        "guard",
        "not a security border",
    ],
    "notebook-runners.svg": [
        "list of runners",
        "choice by person",
        "host fails",
    ],
}

DIAGRAM_HEADINGS = {
    "From the browser to the database": "notebook-chain.svg",
    "The life of a notebook and of its container": "notebook-lifecycle.svg",
    "One container for each person": "notebook-per-person.svg",
    "Where the data and the rights go": "notebook-data-path.svg",
    "Several runners": "notebook-runners.svg",
}

CONTRAST_PAIRS = [
    ("--ink", "--bg", 4.5),
    ("--ink", "--box", 4.5),
    ("--ink", "--planned", 4.5),
    ("--line", "--bg", 3.0),
    ("--accent", "--bg", 3.0),
]


def _svg_colors(name: str, dark: bool) -> dict[str, str]:
    css = "".join(
        s.text or "" for s in _svg_tree(name).iter(f"{SVG}style")
    ).replace("\n", " ")
    light = re.search(r":root\s*\{([^}]*)\}", css)
    assert light, f"{name}: no light colors"
    found = dict(re.findall(r"(--[a-z-]+)\s*:\s*(#[0-9a-fA-F]{6})", light[1]))
    if dark:
        block = re.search(
            r"@media\s*\(prefers-color-scheme:\s*dark\)\s*\{\s*:root\s*"
            r"\{([^}]*)\}",
            css,
        )
        assert block, f"{name}: no dark colors"
        found.update(
            dict(re.findall(r"(--[a-z-]+)\s*:\s*(#[0-9a-fA-F]{6})", block[1]))
        )
    return found


def _uses_dashed(name: str) -> bool:
    text = _svg_text(name)
    for cls in ("plan", "dash"):
        used = f'class="{cls}"' in text
        rule = re.search(r"\." + cls + r"\s*\{([^}]*)\}", text)
        if used and rule and "stroke-dasharray" in rule[1]:
            return True
    return False


@pytest.mark.parametrize("name", FIGURES)
def test_svg_is_well_formed_with_title_and_description(name: str) -> None:
    root = _svg_tree(name)
    assert root.tag == f"{SVG}svg"
    assert root.get("viewBox")
    assert root.get("role") == "img"
    assert (root.findtext(f"{SVG}title") or "").strip()
    assert len((root.findtext(f"{SVG}desc") or "").strip()) > 60


@pytest.mark.parametrize("name", FIGURES)
def test_svg_has_no_script_outside_address_or_embedded_picture(
    name: str,
) -> None:
    text = _svg_text(name)
    assert "<script" not in text
    assert "<image" not in text
    assert "<foreignObject" not in text
    assert not re.search(r"(href|src)\s*=", text)
    assert "http://" not in text.replace("http://www.w3.org/2000/svg", "")
    assert "https://" not in text
    assert "@import" not in text
    assert "url(" not in text


@pytest.mark.parametrize("name,words", list(FIGURES.items()))
def test_svg_shows_the_words_it_has_to_show(
    name: str, words: list[str]
) -> None:
    text = _picture_words(name).lower()
    for word in words:
        assert word in text, f"{name}: {word!r}"


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
@pytest.mark.parametrize("name", FIGURES)
@pytest.mark.parametrize("front,back,least", CONTRAST_PAIRS)
def test_svg_colors_meet_contrast_in_both_themes(
    name: str, dark: bool, front: str, back: str, least: float
) -> None:
    found = _svg_colors(name, dark)
    assert contrast(found[front], found[back]) >= least, (
        f"{name} {'dark' if dark else 'light'}: {front} on {back}"
    )


@pytest.mark.parametrize("name", FIGURES)
def test_svg_light_and_dark_themes_differ(name: str) -> None:
    assert _svg_colors(name, False)["--bg"] != _svg_colors(name, True)["--bg"]


def test_how_it_runs_page_has_five_sections_in_order() -> None:
    assert list(HOW_IT_RUNS_SECTIONS) == list(DIAGRAM_HEADINGS)


@pytest.mark.parametrize("heading,name", list(DIAGRAM_HEADINGS.items()))
def test_each_diagram_section_holds_its_figure_with_alt_text(
    heading: str, name: str
) -> None:
    section = HOW_IT_RUNS_SECTIONS[heading]
    match = re.search(
        r"!\[([^\]]{20,})\]\(\.\./assets/" + name + r"\)", section
    )
    assert match, f"{heading}: no figure {name} with alt text"


@pytest.mark.parametrize("heading", DIAGRAM_HEADINGS)
def test_each_figure_has_a_text_description_under_it(heading: str) -> None:
    section = HOW_IT_RUNS_SECTIONS[heading]
    figure = re.search(r"!\[[^\]]*\]\(\.\./assets/[^)]+\)", section)
    assert figure, heading
    after = section[figure.end() :].strip()
    assert after.startswith("Description of the figure:"), heading
    assert len(after.split("\n\n")[0]) > 150


@pytest.mark.parametrize(
    "heading",
    ["One container for each person", "Several runners"],
)
def test_built_diagram_sections_do_not_say_planned(heading: str) -> None:
    text = _flat(HOW_IT_RUNS_SECTIONS[heading])
    assert "planned" not in text.lower()
    assert "not built yet" not in text


def test_data_path_section_says_guard_is_not_a_security_border() -> None:
    text = _flat(HOW_IT_RUNS_SECTIONS["Where the data and the rights go"])
    assert "not a security border" in text
    assert "notebook_login" in text


def test_how_it_runs_links_to_setup_and_security_and_is_linked() -> None:
    assert "admin-notebook-container.md" in HOW_IT_RUNS
    assert "admin-notebook-security.md" in HOW_IT_RUNS
    assert _is_linked(HOW_IT_RUNS_NAME)


def test_lifecycle_section_says_where_notebooks_live() -> None:
    text = _flat(
        HOW_IT_RUNS_SECTIONS["The life of a notebook and of its container"]
    )
    assert "as files in a folder" in text
    assert "cards in the service database" in text
    assert "variables" in text


@pytest.mark.parametrize("name", FIGURES)
def test_every_figure_shows_what_is_built_so_nothing_is_dashed(
    name: str,
) -> None:
    assert not _uses_dashed(name)


@pytest.mark.parametrize("name", FIGURES)
def test_svg_has_no_empty_or_padded_class(name: str) -> None:
    text = _svg_text(name)
    assert 'class=""' not in text
    assert 'class=" ' not in text


# ------------------------------------------------------ large teams guide


TEAMS_NAME = "admin-notebook-large-teams.md"
TEAMS_PAGE = _page(TEAMS_NAME)
TEAMS_SECTIONS = _sections(TEAMS_PAGE)

TEAMS_HEADINGS = [
    "How much the host needs",
    "Ready examples",
    "Roles and what is kept",
    "What to watch",
    "When something fails",
    "What a person sees at a limit",
    "Where the hiding does not hide",
]


def _sizing_rows() -> dict[str, list[str]]:
    section = TEAMS_SECTIONS["How much the host needs"]
    rows: dict[str, list[str]] = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 7 and cells[1].isdigit():
            rows[cells[0]] = cells
    return rows


def _toml_examples() -> dict[str, str]:
    found: dict[str, str] = {}
    for body in re.findall(r"```toml\n(.*?)```", TEAMS_PAGE, flags=re.DOTALL):
        first = body.splitlines()[0]
        match = re.match(r"# example: (.+)$", first)
        if match:
            found[match[1]] = body
    return found


SIZING_ROWS = _sizing_rows()
TOML_EXAMPLES = _toml_examples()


def _read_runner_toml(body: str, tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "runner.toml"
    path.write_text(body, encoding="utf-8")
    context = click.Context(notebook_runner_command)
    read_config(context, str(path), CONFIG_SPEC)
    return dict(context.default_map or {})


def _sizing_problems(team: str, found: dict[str, Any]) -> list[str]:
    _, _, _, each, memory_mb, containers, _ = SIZING_ROWS[team]
    wrong: list[str] = []
    if found["memory_mb"] != int(memory_mb):
        wrong.append("memory_mb differs from the table")
    if found["total"] != -(-int(containers) * 6 // 5):
        wrong.append("total is not the containers and a fifth more")
    if found["per_person"] < int(each):
        wrong.append("per_person is below the notebooks of an active person")
    return wrong


def _session_table(**limits: Any) -> SessionTable:
    config = RunnerConfig(
        runner_id="r1",
        images={"default": IMAGE},
        defaults=Limits(**limits),
        caps=DEFAULTS,
    )
    return SessionTable(FakeExecutor(), config)


def test_large_teams_page_has_its_sections_in_order() -> None:
    assert list(TEAMS_SECTIONS) == TEAMS_HEADINGS


def test_the_three_teams_are_in_the_sizing_table() -> None:
    assert list(SIZING_ROWS) == [
        "one analyst",
        "a team of 20",
        "100 analysts",
    ]


@pytest.mark.parametrize("team", list(SIZING_ROWS))
def test_sizing_table_numbers_follow_from_inputs(team: str) -> None:
    _, analysts, percent, each, memory_mb, containers, memory_gb = SIZING_ROWS[
        team
    ]
    peak = math.ceil(int(analysts) * int(percent) / 100 * int(each))
    assert int(containers) == peak
    assert float(memory_gb) == pytest.approx(peak * int(memory_mb) / 1024)


def test_the_hundred_analysts_row_matches_reference_sizing() -> None:
    _, analysts, percent, each, memory_mb, containers, memory_gb = SIZING_ROWS[
        "100 analysts"
    ]
    assert (analysts, percent, each, memory_mb) == ("100", "25", "1", "1024")
    assert (containers, float(memory_gb)) == ("25", 25.0)


def test_each_team_has_a_config_example() -> None:
    assert list(TOML_EXAMPLES) == list(SIZING_ROWS)


@pytest.mark.parametrize("team", list(TOML_EXAMPLES))
def test_each_example_is_read_and_fits_its_team(
    team: str, tmp_path: Path
) -> None:
    found = _read_runner_toml(TOML_EXAMPLES[team], tmp_path)
    assert found["total"] > 0
    assert found["per_person"] > 0
    assert _sizing_problems(team, found) == []


@pytest.mark.parametrize(
    "old,new,wrong",
    [
        ("memory_mb = 1024", "memory_mb = 2048", "memory_mb"),
        ("total = 24", "total = 20", "total"),
        ("per_person = 2", "per_person = 1", "per_person"),
    ],
)
def test_the_fit_check_catches_a_spoiled_example(
    old: str, new: str, wrong: str, tmp_path: Path
) -> None:
    team = "a team of 20"
    body = TOML_EXAMPLES[team].replace(old, new)
    assert body != TOML_EXAMPLES[team]
    assert any(
        wrong in line
        for line in _sizing_problems(team, _read_runner_toml(body, tmp_path))
    )


def test_the_advice_of_a_fifth_more_is_in_the_text() -> None:
    assert "a fifth more" in TEAMS_PAGE


def test_an_unknown_runner_config_key_is_refused(tmp_path: Path) -> None:
    with pytest.raises(click.ClickException, match="memory_gb"):
        _read_runner_toml("memory_gb = 1\n", tmp_path)


async def test_the_words_at_the_limit_for_a_person_match_the_runner() -> None:
    table = _session_table(per_person=1)
    await table.start("anna", "one")
    with pytest.raises(ContainerError) as caught:
        await table.start("anna", "two")
    text = _flat(TEAMS_SECTIONS["What a person sees at a limit"])
    assert "you have 1 running notebooks, the most allowed" in str(
        caught.value
    )
    assert "you have N running notebooks, the most allowed" in text
    assert "Stop another notebook first." in text


async def test_the_words_at_the_limit_of_the_runner_match_the_runner() -> None:
    table = _session_table(total=1)
    await table.start("anna", "one")
    with pytest.raises(ContainerError) as caught:
        await table.start("boris", "one")
    text = _flat(TEAMS_SECTIONS["What a person sees at a limit"])
    assert "the runner has all its containers in use" in str(caught.value)
    assert "the runner has all its containers in use" in text
    assert "ask the administrator to raise the total" in text


def test_large_teams_statements_and_links() -> None:
    roles_text = _flat(TEAMS_SECTIONS["Roles and what is kept"])
    assert "planned" not in roles_text.lower()
    assert "notebook_login" in roles_text
    assert "output_retention_days" in roles_text

    examples_text = _flat(TEAMS_SECTIONS["Ready examples"])
    assert "notebook_runners" in examples_text
    assert "planned" not in examples_text.lower()
    assert "one runner" in examples_text

    hiding_text = TEAMS_SECTIONS["Where the hiding does not hide"]
    assert "admin-notebook-security.md" in hiding_text
    assert "aggregations" in hiding_text
    assert "Frame" in hiding_text

    assert "admin-notebook-how-it-runs.md" in TEAMS_PAGE
    assert "admin-notebook-container.md" in TEAMS_PAGE
    assert _is_linked(TEAMS_NAME)
