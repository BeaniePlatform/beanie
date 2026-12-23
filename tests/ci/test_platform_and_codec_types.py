"""Type-checker guard for the Extended JSON codec, editing tests, and platform modules.

Both mypy and pyright must accept these modules with zero errors and without
silencing annotations.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

SILENCING_COMMENT = re.compile(
    r"(?:type\s*:\s*ignore|pyright\s*:\s*ignore|\bnoqa\b)",
    re.IGNORECASE,
)

TARGETS: tuple[str, ...] = (
    "beanie/_codec/ejson.py",
    "tests/admin/test_editing.py",
    "beanie/platform/access/_accounts.py",
    "beanie/platform/access/_role.py",
    "beanie/platform/access/_role_texts.py",
    "beanie/platform/admin/_app.py",
    "beanie/platform/admin/_notebook_setup.py",
    "beanie/platform/admin/_role_form.py",
)


def _pyright_command() -> list[str]:
    sibling = Path(sys.executable).parent / "pyright"
    if sibling.is_file():
        return [str(sibling), "--pythonpath", sys.executable]
    found = shutil.which("pyright")
    if found is not None:
        return [found, "--pythonpath", sys.executable]
    pytest.skip("pyright is not installed in this environment")


def test_codec_editing_and_platform_modules_pass_mypy() -> None:
    pytest.importorskip("mypy")
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--no-incremental",
            *TARGETS,
        ],
        capture_output=True,
        text=True,
        cwd=REPOSITORY,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_codec_editing_and_platform_modules_pass_pyright() -> None:
    command = _pyright_command()
    done = subprocess.run(
        [*command, *TARGETS],
        capture_output=True,
        text=True,
        cwd=REPOSITORY,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_codec_editing_and_platform_modules_have_no_silencing_comments() -> (
    None
):
    offenders: list[str] = []
    for rel in TARGETS:
        source = (REPOSITORY / rel).read_text(encoding="utf-8")
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for token in tokens:
            if token.type == tokenize.COMMENT and SILENCING_COMMENT.search(
                token.string
            ):
                offenders.append(f"{rel}:{token.start[0]}: {token.string}")
    assert not offenders, "\n".join(offenders)
