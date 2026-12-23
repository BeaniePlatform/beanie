"""The install page lists every extra of `pyproject.toml` (audit S6d-006 and
S6d-008), and no page gives a line that cannot start what it installs."""

import re
import tomllib

from tests.support.process import REPOSITORY

# the groups of the repository itself: not extras for a user. `ci`, `queue`,
# `auth` and `auth-compat` are not left out: each gets one short mention on the
# install page (an empty extra, or one for the checks of the repository).
GROUPS = {"test", "doc"}
INSTALL_LINE = re.compile(
    r"""(?:pip|uv|poetry)\b[^\n]*?install[^\n]*?beanie\[([^\]]*admin-chat[^\]]*)\]"""
)


def _extras() -> list[str]:
    project = tomllib.loads(
        (REPOSITORY / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    return [n for n in project["optional-dependencies"] if n not in GROUPS]


def test_every_extra_is_named_on_the_install_page() -> None:
    text = (REPOSITORY / "docs" / "index.md").read_text(encoding="utf-8")
    missing = [
        name
        for name in _extras()
        if f"beanie[{name}]" not in text and f"`{name}`" not in text
    ]
    assert missing == []


def test_the_page_says_which_system_package_gssapi_needs() -> None:
    text = (REPOSITORY / "docs" / "index.md").read_text(encoding="utf-8")
    assert any(
        "libkrb5-dev" in line and "gssapi" in line
        for line in text.splitlines()
    )


def test_every_install_line_of_the_assistant_includes_the_admin_extra() -> (
    None
):
    lines = [
        (path, extras)
        for path in sorted((REPOSITORY / "docs").rglob("*.md"))
        for extras in INSTALL_LINE.findall(path.read_text(encoding="utf-8"))
    ]
    assert lines
    alone = [
        (path.name, extras)
        for path, extras in lines
        if "admin" not in [e.strip() for e in extras.split(",")]
    ]
    assert alone == []
