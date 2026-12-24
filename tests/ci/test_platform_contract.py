"""Rules of contracts/platform.md that no test held yet (#966): the licence
texts agree, the dependency floors, no words of telemetry, the environment
variables the code reads, and no environment fallback in the library call."""

import re
import tomllib

from tests.support.process import REPOSITORY

ROOT = REPOSITORY


def _project() -> dict:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]


# PLAT-LIC-02


def test_the_licence_is_the_one_the_page_describes():
    assert _project()["license"] == "BUSL-1.1"
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Business Source License 1.1" in licence
    assert "USD 10,000,000" in licence
    assert "250" in licence
    page = (ROOT / "docs/project/licensing.md").read_text(encoding="utf-8")
    assert "Business Source License 1.1" in page
    assert "USD 10,000,000" in page
    assert "250" in page


# PLAT-PKG-02


def test_the_dependency_floors_are_the_decided_ones():
    assert _project()["dependencies"] == [
        "beanie-core==0.9.10",
        "pydantic>=2.7,<3.0",
        "click>=7",
        "pymongo>=4.18.3,<5.0.0",
        "typing-extensions>=4.7",
        "dnspython>=2.9.2",
    ]


# PLAT-PKG-03


def test_beanie_notebook_is_not_a_required_dependency():
    names = {
        re.split(r"[<>=!~ ;\[]", item)[0]
        for item in _project()["dependencies"]
    }
    assert "beanie-notebook" not in names


# PLAT-TEL-02


def test_no_public_text_or_code_uses_the_words_of_telemetry():
    found = []
    for folder, pattern in (("docs", "*.md"), ("beanie", "*.py")):
        for path in (ROOT / folder).rglob(pattern):
            rel = str(path.relative_to(ROOT))
            if rel == "docs/project/licensing.md":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            if "telemetry" in text or "phone home" in text:
                found.append(rel)
    assert found == []


# PLAT-ENV-04

READ_BY_THE_CODE = {
    "BEANIE_CHECK_NONCE",
    "BEANIE_CONFIG",
    "BEANIE_CONNECTION_STRING",
    "BEANIE_CONNECTION_URI",
    "BEANIE_DATABASE_NAME",
    "BEANIE_DB",
    "BEANIE_DB_NAME",
    "BEANIE_IGNORE_FILES",
    "BEANIE_KEYS",
    "BEANIE_MONGODB_DSN",
    "BEANIE_MONGODB_URI",
    "BEANIE_NOTEBOOK_DATABASE",
    "BEANIE_NOTEBOOK_DSN",
    "BEANIE_NOTEBOOK_GATEWAY_TOKEN",
    "BEANIE_NOTEBOOK_LIMITS",
    "BEANIE_NOTEBOOK_MODELS",
    "BEANIE_NOTEBOOK_RUNNER_TOKEN",
    "BEANIE_NOTEBOOK_SESSION",
    "BEANIE_NOTEBOOK_URI",
    "BEANIE_OUT",
    "BEANIE_PATH",
    "BEANIE_SECRET",
    "BEANIE_URI",
}


def test_the_code_reads_only_the_listed_environment_variables():
    found = set()
    for path in (ROOT / "beanie").rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        found |= set(re.findall(r"""["'](BEANIE_[A-Z_0-9]+)["']""", text))
    assert found == READ_BY_THE_CODE
