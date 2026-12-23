"""The chat bot recipes are not part of 3.0 (BEANI-1938, decision of Roman,
question 117 B).

There is no bots page, no page links to it, the five recipe test files and the
eleven test dependencies of the bot libraries are gone, and no source, test or
docs file names a bot library. The changelog and the old articles are about
other versions and are left out, and so is this file, which has to name them.
"""

import tomllib
from pathlib import Path

from tests.support.process import REPOSITORY

REPO = REPOSITORY
THIS = Path(__file__).resolve()

LIBRARIES = (
    "discord.py",
    "aiogram",
    "python-telegram-bot",
    "slack-bolt",
    "telethon",
    "pyrogram",
    "matrix-nio",
    "mattermostautodriver",
    "microsoft-agents-hosting-core",
    "microsoft-agents-hosting-fastapi",
    "microsoft-agents-authentication-msal",
)
WORDS = (
    "discord",
    "slack_bolt",
    "slack-bolt",
    "aiogram",
    "telegram",
    "telethon",
    "pyro" + "gram",
    "matrix-nio",
    "mattermost",
    "microsoft_agents",
    "microsoft-agents",
)
RECIPE_TESTS = (
    "test_discord_recipe.py",
    "test_slack_recipe.py",
    "test_telegram_recipes.py",
    "test_telegram_clients_recipe.py",
    "test_chat_platforms_recipe.py",
)


def _dependency_names() -> set[str]:
    project = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))
    lines: list[str] = list(project["project"].get("dependencies", []))
    for group in project["project"].get("optional-dependencies", {}).values():
        lines.extend(group)
    for group in project.get("dependency-groups", {}).values():
        lines.extend(item for item in group if isinstance(item, str))
    names = set()
    for line in lines:
        name = line
        for mark in ("[", ">", "<", "=", "!", "~", ";", " "):
            name = name.split(mark)[0]
        names.add(name.lower().replace("_", "-"))
    return names


def test_there_is_no_bots_page():
    assert not (REPO / "docs" / "batteries" / "bots.md").exists()


def test_no_docs_page_links_to_a_bots_page():
    linking = [
        str(path.relative_to(REPO))
        for path in sorted((REPO / "docs").rglob("*.md"))
        if "bots.md" in path.read_text(encoding="utf-8", errors="ignore")
        and "articles" not in path.parts
        and path.name != "changelog.md"
    ]
    assert linking == []


def test_the_five_recipe_test_files_are_gone():
    present = [
        name
        for name in RECIPE_TESTS
        if (REPO / "tests" / "integrations" / name).exists()
    ]
    assert present == []


def test_no_bot_library_is_a_dependency():
    assert _dependency_names() & set(LIBRARIES) == set()


def test_no_file_names_a_bot_library():
    hits = []
    for folder, pattern in (
        ("beanie", "*.py"),
        ("tests", "*.py"),
        ("docs", "*.md"),
    ):
        for path in sorted((REPO / folder).rglob(pattern)):
            if (
                path.resolve() == THIS
                or "articles" in path.parts
                or path.name == "changelog.md"
            ):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            hits.extend(
                f"{path.relative_to(REPO)}: {word}"
                for word in WORDS
                if word in text
            )
    pyproject = (REPO / "pyproject.toml").read_text("utf-8").lower()
    hits.extend(
        f"pyproject.toml: {word}" for word in WORDS if word in pyproject
    )
    assert hits == []
