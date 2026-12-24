"""Contract checks for Beanie v3 licensing (BSL 1.1 with third-party notices), beanie.one contact
emails, and root SECURITY.md."""

from __future__ import annotations

import re
from pathlib import Path

from tests.support.process import REPOSITORY

ROOT: Path = REPOSITORY
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
OLD_DOMAIN_EMAIL_RE = re.compile(
    r"[a-zA-Z0-9._%+-]+@beanie-odm\.(?:com|dev)\b",
    re.IGNORECASE,
)
ROLE_EMAIL_RE = re.compile(
    r"\b(licensing|security|support|privacy|hello|noreply)@([a-zA-Z0-9.-]+)\b",
    re.IGNORECASE,
)
V3_EXEMPT_TERMS_RE = re.compile(
    r"\b(?:docs/?|documentation|readme(?:\.md)?|tests/?)\b",
    re.IGNORECASE,
)


def _markdown_section(text: str, heading: str) -> str:
    start = text.find(heading)
    assert start != -1, f"Missing heading {heading!r}"
    rest = text[start + len(heading) :]
    match = re.search(r"\n##\s+", rest)
    return rest[: match.start()] if match else rest


def _sentences(text: str) -> list[str]:
    return [
        chunk.strip()
        for chunk in re.split(r"(?<=[.!?])\s+|\n+", text)
        if chunk.strip()
    ]


def test_security_md_exists_and_documents_private_reporting() -> None:
    security_path = ROOT / "SECURITY.md"
    assert security_path.is_file(), "Missing root SECURITY.md"

    text = security_path.read_text(encoding="utf-8")
    lower = text.lower()
    emails = {m.group(0).lower() for m in EMAIL_RE.finditer(text)}
    assert "security@beanie.one" in emails
    non_beanie_one = sorted(
        e for e in emails if not e.endswith("@beanie.one")
    )
    assert non_beanie_one == [], (
        f"SECURITY.md must only use beanie.one emails, found: {non_beanie_one}"
    )
    assert not OLD_DOMAIN_EMAIL_RE.search(text)
    assert "beanie-odm.com" not in lower

    # Must explicitly prohibit public issues / public disclosure.
    assert re.search(
        r"\b(?:do not|don't|never|avoid)\b[^.\n]{0,80}"
        r"\b(?:public|issue|issues|disclos)",
        lower,
    ), "SECURITY.md must instruct reporters not to open public issues"
    assert not re.search(r"\bno\s+(?:response|disclosure|acknowledg)", lower)
    assert re.search(r"\b(?:include|provide)\b", lower)
    assert "version" in lower
    assert "reproduce" in lower or "reproduction" in lower
    assert re.search(r"\b(?:acknowledge|respond|response)\b", lower)
    assert re.search(r"\bdisclos(?:e|ure)\b", lower)


def test_license_file_uses_bsl_and_beanie_one_licensing_email() -> None:
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Business Source License 1.1" in text
    assert "Licensor:             Beanie Platform LLC" in text
    assert "licensing@beanie.one" in text
    assert "licensing@beanie-odm.com" not in text
    assert "beanie-odm.com" not in text.lower()
    assert "Change Date:          2029-12-22" in text
    for forbidden in (
        "Transition Period",
        "Financial Investor",
        "Test data",
        "Successor",
    ):
        assert forbidden not in text, (
            f"LICENSE must stay in classic BSL 1.1 shape without custom "
            f"clause {forbidden!r}"
        )


def test_rust_core_packages_matching_bsl_license() -> None:
    root_license = (ROOT / "LICENSE").read_text(encoding="utf-8")
    rust_license = (ROOT / "rust" / "LICENSE").read_text(encoding="utf-8")
    assert rust_license == root_license, (
        "rust/LICENSE must stay byte-for-byte identical to root LICENSE"
    )
    rust_pyproject = (ROOT / "rust" / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert 'license = "BUSL-1.1"' in rust_pyproject
    assert 'license-files = ["LICENSE", "THIRD-PARTY-NOTICES.txt"]' in rust_pyproject


def test_rust_core_has_ascii_readme_and_pyproject_readme_field() -> None:
    import tomllib

    rust_pyproject = tomllib.loads(
        (ROOT / "rust" / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert rust_pyproject["project"].get("readme") == "README.md"

    rust_readme = (ROOT / "rust" / "README.md").read_text(encoding="utf-8")
    assert rust_readme.isascii(), "rust/README.md must be 100% ASCII"
    for required in (
        "beanie-core",
        "beanie>=3.0.0b1",
        "Python 3.11+",
        "https://beanie.one",
        "https://docs.beanie.one",
        "https://github.com/BeaniePlatform/beanie",
        "Business Source License 1.1",
        "licensing@beanie.one",
        "2029-12-22",
    ):
        assert required in rust_readme, f"rust/README.md missing {required!r}"


def test_readme_reflects_100_percent_bsl_badge_and_beanie_one_contact() -> (
    None
):
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "beanie-odm.com" not in text.lower()

    badge_re = re.compile(
        r"\[!\[License[^\]]*BSL[^\]]*\]\([^)]+\)\]\((?:\.?/?|https://github\.com/BeaniePlatform/beanie/blob/main/)LICENSE\)",
        re.IGNORECASE,
    )
    assert badge_re.search(text), (
        "README.md must include a BSL 1.1 license badge linking to LICENSE"
    )

    license_heading = "## License"
    license_section = _markdown_section(text, license_heading)
    outside_license = text.replace(license_heading + license_section, "")
    assert "apache" not in outside_license.lower(), (
        "README.md must not contain Apache references outside ## License"
    )

    assert "Business Source License 1.1" in license_section
    assert "licensing@beanie.one" in license_section
    assert "100%" not in license_section
    assert "third-party" in license_section.lower()

    apache_sentences = [
        s for s in _sentences(license_section) if "apache" in s.lower()
    ]
    assert apache_sentences, (
        "README.md ## License should keep the historical pre-3.0 Apache note"
    )
    for sentence in apache_sentences:
        low = sentence.lower()
        assert (
            "beanie 2" in low
            or "earlier apache-licensed" in low
            or "before 3.0" in low
        ), f"Unexpected Apache sentence in README.md: {sentence!r}"
        assert not V3_EXEMPT_TERMS_RE.search(sentence), (
            f"README.md must not exempt docs/README/tests from BSL: "
            f"{sentence!r}"
        )


def test_notice_has_no_v3_apache_exception_for_docs_or_tests() -> None:
    text = (ROOT / "NOTICE").read_text(encoding="utf-8")
    normalized = " ".join(text.split())
    assert "Business Source License 1.1" in normalized
    assert "except the parts named below" not in normalized.lower()
    for forbidden in (
        "docs/LICENSE",
        "docs/NOTICE",
        "tests/LICENSE",
        "tests/NOTICE",
        "README.md",
        "`docs/`",
        "tests/",
    ):
        assert forbidden not in text, (
            f"Stale v3 Apache exception token {forbidden!r} in NOTICE"
        )

    paragraphs = [
        " ".join(p.split())
        for p in re.split(r"\n\s*\n", text.strip())
        if p.strip()
    ]
    assert any(
        "business source license 1.1" in p.lower()
        and "except" not in p.lower()
        for p in paragraphs
    ), "NOTICE must state BSL 1.1 applies to the Beanie 3 repository"

    for para in paragraphs:
        low = para.lower()
        if "apache" not in low:
            continue
        is_historical_v2 = (
            (
                "beanie 2.x" in low
                or "earlier apache-licensed" in low
                or "before 3.0" in low
            )
            and "business source license 1.1" in low
        )
        is_third_party = "resvg" in low
        assert is_historical_v2 or is_third_party, (
            f"Unexpected Apache paragraph in NOTICE: {para!r}"
        )
        if is_historical_v2:
            assert "except" not in low
            assert not V3_EXEMPT_TERMS_RE.search(para)

    # Historical v2 note and third-party attributions remain intact.
    assert (
        "beanie 2.x" in normalized.lower()
        or "earlier apache-licensed" in normalized.lower()
    )
    assert "Apache License, Version 2.0" in normalized
    for third_party in ("htmx", "Inter", "JetBrains Mono", "Lucide", "resvg-py"):
        assert third_party in text


def test_no_stale_apache_license_files_in_docs_or_tests() -> None:
    for rel in ("docs/LICENSE", "docs/NOTICE", "tests/LICENSE", "tests/NOTICE"):
        assert not (ROOT / rel).exists(), f"Stale Apache license file: {rel}"


def test_licensing_doc_has_no_docs_apache_exception_and_names_beanie_one() -> (
    None
):
    text = (ROOT / "docs" / "project" / "licensing.md").read_text(
        encoding="utf-8"
    )
    assert "Business Source License 1.1" in text
    assert "licensing@beanie.one" in text
    assert "beanie-odm.com" not in text.lower()
    for forbidden in (
        "docs/LICENSE",
        "docs/NOTICE",
        "tests/LICENSE",
        "tests/NOTICE",
        "90 days",
        "transition period",
    ):
        assert forbidden not in text.lower()
    assert "apply to the beanie 3 source code" not in text.lower(), (
        "docs/project/licensing.md must not limit BSL 1.1 to source code only"
    )

    apache_lines = [
        line.strip()
        for line in text.splitlines()
        if "apache" in line.lower()
    ]
    assert apache_lines, (
        "docs/project/licensing.md should keep historical Beanie 2 Apache note"
    )
    for line in apache_lines:
        low = line.lower()
        assert (
            "beanie 2" in low or "`v2`" in low or "before 3.0" in low
        ), f"Unexpected Apache mention in licensing.md: {line!r}"
        assert not V3_EXEMPT_TERMS_RE.search(line), (
            f"licensing.md must not exempt docs/README/tests from BSL: "
            f"{line!r}"
        )


def test_no_old_beanie_domain_contact_emails_in_repo_root_or_docs() -> None:
    root_files = [
        ROOT / name
        for name in (
            "LICENSE",
            "NOTICE",
            "README.md",
            "SECURITY.md",
            "CONTRIBUTING.md",
            "CODE_OF_CONDUCT.md",
            "pyproject.toml",
            "rust/Cargo.toml",
        )
        if (ROOT / name).is_file()
    ]
    doc_files = sorted((ROOT / "docs").rglob("*.md"))
    scanned = root_files + doc_files

    bad_old: list[str] = []
    bad_role: list[str] = []
    for path in scanned:
        content = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        for match in OLD_DOMAIN_EMAIL_RE.finditer(content):
            bad_old.append(f"{rel}: {match.group(0)}")
        for match in ROLE_EMAIL_RE.finditer(content):
            domain = match.group(2).lower()
            if "beanie" in domain and domain != "beanie.one":
                bad_role.append(f"{rel}: {match.group(0)}")

    assert bad_old == [], f"Old beanie-odm contact emails found: {bad_old}"
    assert bad_role == [], f"Non-beanie.one role emails found: {bad_role}"


def test_root_and_rust_license_stay_in_sync_with_change_date() -> None:
    root_license = (ROOT / "LICENSE").read_text(encoding="utf-8")
    rust_license = (ROOT / "rust" / "LICENSE").read_text(encoding="utf-8")
    assert root_license == rust_license, (
        "rust/LICENSE must stay identical to the repository root LICENSE"
    )
    match = re.search(r"Change Date:\s*(\d{4}-\d{2}-\d{2})", root_license)
    assert match is not None, "LICENSE must declare an ISO Change Date"


def test_rust_cargo_lock_matches_third_party_notices() -> None:
    import tomllib

    lock = tomllib.loads(
        (ROOT / "rust" / "Cargo.lock").read_text(encoding="utf-8")
    )
    notices = (ROOT / "rust" / "THIRD-PARTY-NOTICES.txt").read_text(
        encoding="utf-8"
    )
    missing: list[str] = []
    referenced_nums: set[str] = set()
    for pkg in lock.get("package", []):
        name = str(pkg["name"])
        version = str(pkg["version"])
        if name == "beanie-core":
            continue
        pattern = re.compile(
            rf"^{re.escape(name)}\s+{re.escape(version)}\s+\|\s+[^|]+\|\s+([0-9,\s]+)$",
            re.MULTILINE,
        )
        match = pattern.search(notices)
        if match is None:
            missing.append(f"{name} {version}")
        else:
            for num in re.findall(r"\d+", match.group(1)):
                referenced_nums.add(num)
    assert missing == [], (
        f"rust/THIRD-PARTY-NOTICES.txt is missing exact Cargo.lock crates: {missing}"
    )
    for num in sorted(referenced_nums, key=int):
        assert re.search(rf"^Text {num}$", notices, re.MULTILINE), (
            f"rust/THIRD-PARTY-NOTICES.txt missing license Text {num}"
        )

    rust_pyproject = tomllib.loads(
        (ROOT / "rust" / "pyproject.toml").read_text(encoding="utf-8")
    )
    license_files = set(rust_pyproject["project"].get("license-files", []))
    assert {"LICENSE", "THIRD-PARTY-NOTICES.txt"} <= license_files


def test_licensing_faq_and_trademarks_and_publishing_consistency() -> None:
    licensing_doc = (ROOT / "docs" / "project" / "licensing.md").read_text(
        encoding="utf-8"
    )
    assert "follow the definition in `license`" not in licensing_doc.lower()
    assert "follow the definition in license" not in licensing_doc.lower()
    assert "relevant reporting period" in licensing_doc.lower()
    assert "beanie 2.x and earlier apache-licensed releases" in licensing_doc.lower()

    trademarks = (ROOT / "TRADEMARKS.md").read_text(encoding="utf-8")
    assert "Roman Korolev" in trademarks
    assert "Beanie Platform LLC" in trademarks
    assert "\u00ae" not in trademarks

    publishing = (ROOT / "docs" / "project" / "publishing.md").read_text(
        encoding="utf-8"
    )
    assert "does not publish" not in publishing.lower()
    assert "**Publish docs**" not in publishing
