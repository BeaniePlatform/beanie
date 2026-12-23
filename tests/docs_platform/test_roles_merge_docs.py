"""Scenario and contract checks for the Roles and merging documentation page.

Every worked Python example in `docs/batteries/roles.md` runs in order, any
`text` block right after a Python block matches its printed output, and each
required merge/SSO scenario is verified against real `Effective` / `OIDC`
ground truth.
"""

from __future__ import annotations

import contextlib
import io
import re

from beanie._modes import Mode
from beanie._rights import DATA_RIGHTS, Right
from beanie.auth.oauth import OIDC
from beanie.platform.access import Effective
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "batteries" / "roles.md"
AUTH_PAGE = REPOSITORY / "docs" / "batteries" / "auth.md"
ADMIN_SERVER_PAGE = REPOSITORY / "docs" / "batteries" / "admin-server.md"
NAV_CONFIG = REPOSITORY / "zensical.toml"

CODE_AND_OUTPUT = re.compile(
    r"```python\n(?P<code>.*?)```\n(?:\n```text\n(?P<out>.*?)```\n)?",
    re.DOTALL,
)


def _page_text() -> str:
    assert PAGE.is_file(), f"missing docs page: {PAGE}"
    return PAGE.read_text(encoding="utf-8")


def _sections(text: str, level: int = 2) -> dict[str, str]:
    hashes = "#" * level
    parts = re.split(rf"^{hashes} (.+)$", text, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _mode_table_rows(section: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in section.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if not cells or cells[0].startswith("---") or cells[0] == "Mode":
            continue
        rows.append(cells)
    return rows


def _run_section_example(
    section_body: str, section_name: str, namespace: dict[str, object]
) -> tuple[str, str, str]:
    blocks = list(CODE_AND_OUTPUT.finditer(section_body))
    assert len(blocks) >= 1, (
        f"section {section_name!r} must have a ```python example block"
    )
    match = blocks[0]
    code = match["code"]
    expected_out = match["out"]
    assert expected_out is not None, (
        f"section {section_name!r} python block must have a matching ```text block"
    )
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(code, str(PAGE), "exec"), namespace)
    actual_out = out.getvalue().strip()
    assert actual_out == expected_out.strip(), (
        f"section {section_name!r} stdout mismatch"
    )
    return code, actual_out, expected_out.strip()


def test_roles_page_exists_is_plain_ascii_and_is_listed_in_nav() -> None:
    text = _page_text()
    assert text.isascii(), "docs/batteries/roles.md must be plain ASCII"
    nav = NAV_CONFIG.read_text(encoding="utf-8")
    assert "batteries/roles.md" in nav


def test_auth_and_admin_server_pages_link_to_roles_page() -> None:
    text = _page_text()
    auth_text = AUTH_PAGE.read_text(encoding="utf-8")
    admin_text = ADMIN_SERVER_PAGE.read_text(encoding="utf-8")
    assert "roles.md" in auth_text
    assert "roles.md" in admin_text
    assert "auth.md" in text
    assert "admin-server.md" in text


def test_the_modes_table_covers_all_three_modes_and_their_data_rights() -> (
    None
):
    sections = _sections(_page_text(), level=2)
    assert "The three modes" in sections, list(sections)
    rows = _mode_table_rows(sections["The three modes"])
    assert len(rows) == len(Mode), rows

    expected_modes = [Mode.READ_ONLY, Mode.NO_DELETE, Mode.FULL]
    for row, mode in zip(rows, expected_modes, strict=True):
        assert len(row) >= 2, row
        mode_cell, rights_cell = row[0], row[1]
        assert mode.name in mode_cell, row
        assert mode.value in mode_cell, row
        allowed = mode.rights
        for right in allowed:
            assert right.label in rights_cell or right.value in rights_cell, (
                mode,
                right,
                rights_cell,
            )
        disallowed = set(DATA_RIGHTS) - allowed
        for right in disallowed:
            assert right.label not in rights_cell, (mode, right, rights_cell)
            assert (
                re.search(
                    rf"(?<![a-z_-]){re.escape(right.value)}(?![a-z_-])",
                    rights_cell,
                )
                is None
            ), (mode, right, rights_cell)


def test_the_merge_rules_narrowing_warning_and_admin_rule_are_stated() -> None:
    text = _page_text()
    lower = text.lower()
    assert "union" in lower
    assert "exclusion" in lower
    assert "ceiling" in lower
    assert "only narrow through an exclusion" in lower
    assert "never by having a lower mode" in lower
    assert "ADMINISTRATOR" in text
    assert "Collections.ALL" in text
    assert "Collections.NON_SENSITIVE" in text
    assert "Collections.SELECTED" in text
    assert "sensitive collection" in lower
    assert "warn" in lower
    assert "--models" in text
    assert "panel" in lower
    assert "group_roles" in text
    assert "OIDC" in text


def test_worked_examples_cover_every_required_scenario_and_match_ground_truth() -> (
    None
):
    text = _page_text()
    h2_sections = _sections(text, level=2)
    assert "Worked examples" in h2_sections, list(h2_sections)
    assert "SSO group sync" in h2_sections, list(h2_sections)

    examples_body = h2_sections["Worked examples"]
    sub_sections = _sections(examples_body, level=3)
    required_subsections = [
        "Two roles",
        "Three roles",
        "Exclusion wins over any role",
        "SELECTED plus NON_SENSITIVE",
        "Adding a role can only narrow through an exclusion",
    ]
    for title in required_subsections:
        assert title in sub_sections, (title, list(sub_sections))

    # 1. Two roles
    ns_two: dict[str, object] = {}
    code_two, out_two, _ = _run_section_example(
        sub_sections["Two roles"], "Two roles", ns_two
    )
    assert "AccessRole(" in code_two
    assert "Principal(" in code_two or "effective(" in code_two
    eff_two = ns_two.get("eff")
    assert isinstance(eff_two, Effective)
    assert len(eff_two.parts) == 2
    assert eff_two.mode_on("Customer") is Mode.NO_DELETE
    assert eff_two.mode_on("Invoice") is Mode.READ_ONLY
    assert eff_two.mode_on("Order") is Mode.NO_DELETE
    assert eff_two.mode_on("Salary") is None
    assert eff_two.holds(Right.NOTEBOOK)
    assert not eff_two.holds(Right.EXPORT, "Customer")
    assert "no-delete" in out_two
    assert "read-only" in out_two

    # 2. Three roles
    ns_three: dict[str, object] = {}
    code_three, out_three, _ = _run_section_example(
        sub_sections["Three roles"], "Three roles", ns_three
    )
    assert "AccessRole(" in code_three
    assert "Principal(" in code_three or "effective(" in code_three
    eff_three = ns_three.get("eff")
    assert isinstance(eff_three, Effective)
    assert len(eff_three.parts) == 3
    assert eff_three.mode_on("Invoice") is Mode.FULL
    assert eff_three.mode_on("Order") is Mode.NO_DELETE
    assert eff_three.holds(Right.DELETE, "Invoice")
    assert not eff_three.holds(Right.DELETE, "Order")
    assert "full" in out_three

    # 3. Exclusion wins over any role
    ns_excl: dict[str, object] = {}
    code_excl, out_excl, _ = _run_section_example(
        sub_sections["Exclusion wins over any role"],
        "Exclusion wins over any role",
        ns_excl,
    )
    assert "exclude=" in code_excl
    eff_excl = ns_excl.get("eff")
    assert isinstance(eff_excl, Effective)
    assert eff_excl.excluded
    assert eff_excl.mode_on("Salary") is None
    assert not eff_excl.sees("Salary")
    assert eff_excl.mode_on("Order") is Mode.FULL
    assert "None" in out_excl

    # 4. SELECTED plus NON_SENSITIVE
    ns_sel: dict[str, object] = {}
    code_sel, out_sel, _ = _run_section_example(
        sub_sections["SELECTED plus NON_SENSITIVE"],
        "SELECTED plus NON_SENSITIVE",
        ns_sel,
    )
    assert "Collections.NON_SENSITIVE" in code_sel
    assert "Collections.SELECTED" in code_sel
    eff_sel = ns_sel.get("eff")
    assert isinstance(eff_sel, Effective)
    assert eff_sel.sees("Customer")
    assert eff_sel.sees("Invoice")
    assert eff_sel.mode_on("Customer") is not None
    assert "True" in out_sel

    # 5. Adding a role can only narrow through an exclusion
    ns_narrow: dict[str, object] = {}
    code_narrow, out_narrow, _ = _run_section_example(
        sub_sections["Adding a role can only narrow through an exclusion"],
        "Adding a role can only narrow through an exclusion",
        ns_narrow,
    )
    assert "Mode.READ_ONLY" in code_narrow
    assert "exclude=" in code_narrow
    without_excl = ns_narrow.get("without_exclusion")
    with_excl = ns_narrow.get("with_exclusion")
    assert isinstance(without_excl, Effective)
    assert isinstance(with_excl, Effective)
    assert without_excl.mode_on("Order") is Mode.NO_DELETE
    assert with_excl.mode_on("Order") is None
    assert "no-delete" in out_narrow
    assert "None" in out_narrow

    # 6. SSO group sync
    ns_sso: dict[str, object] = {}
    code_sso, out_sso, _ = _run_section_example(
        h2_sections["SSO group sync"], "SSO group sync", ns_sso
    )
    assert "OIDC(" in code_sso
    assert "group_roles=" in code_sso
    provider = ns_sso.get("provider")
    assert isinstance(provider, OIDC)
    assert provider.group_roles is not None
    assert len(provider.group_roles) >= 3
    eff_sso = ns_sso.get("eff")
    assert isinstance(eff_sso, Effective)
    assert len(eff_sso.parts) >= 2
    assert eff_sso.mode_on("Customer") is Mode.NO_DELETE
    assert eff_sso.mode_on("Salary") is None
    assert eff_sso.holds(Right.NOTEBOOK)
    assert "no-delete" in out_sso
