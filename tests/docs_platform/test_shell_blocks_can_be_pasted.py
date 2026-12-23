"""The image page can be pasted into a shell (audit S6-008, 009).

A backslash at the end of a line continues the command only when nothing
follows it: `\\  # (1)!` escapes a blank, the command ends there, and the
rest of the block runs as other commands. The first user of an image
deployment gets a password, from a terminal."""

import re

from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "batteries" / "docker-images.md"
FENCE = re.compile(
    r"^([ \t]*)```(shell|bash|sh|console)\b.*?\n(.*?)^\1```", re.M | re.S
)
# a backslash, then blanks, then a word (a marker) or the end of the line
BROKEN_CONTINUATION = re.compile(r"\\[ \t]+(\S|$)")
TERMINAL = re.compile(
    r"(?<!\S)(-it|-ti|--interactive\b.*--tty|-i\b.*\s-t)(?!\S)"
)


def page_text() -> str:
    return PAGE.read_text(encoding="utf-8")


def test_the_page_has_shell_blocks() -> None:
    assert FENCE.search(page_text()), "no shell block found on the image page"


def test_no_shell_line_ends_with_a_backslash_that_something_follows() -> None:
    text = page_text()
    broken = []
    for match in FENCE.finditer(text):
        first = text.count("\n", 0, match.start(3)) + 1
        for number, line in enumerate(match[3].splitlines()):
            if BROKEN_CONTINUATION.search(line):
                broken.append(f"line {first + number}: {line.strip()}")
    assert broken == [], (
        "a backslash must be the last character of its line; put the "
        "annotation marker on a line of its own:\n" + "\n".join(broken)
    )


def test_every_first_user_command_gives_a_password_from_a_terminal() -> None:
    commands = [
        line
        for line in page_text().splitlines()
        if "user create" in line and "docker " in line
    ]
    assert commands, "the page shows no docker command that makes a user"
    for line in commands:
        assert "--password" in line, f"no password in: {line}"
        assert TERMINAL.search(line), (
            f"no terminal (-it) for the password prompt in: {line}"
        )


def test_the_compose_steps_make_the_first_user() -> None:
    sections = re.split(r"^## ", page_text(), flags=re.M)
    steps = [s for s in sections if s.lower().startswith("compose")]
    assert len(steps) == 1, (
        "expected one section whose heading starts with 'Compose'; "
        f"found {len(steps)}"
    )
    section = steps[0]
    assert "user create" in section, (
        "the compose steps never make a user: both services stop at start "
        "with 'there are no users yet' and are started again without end"
    )
