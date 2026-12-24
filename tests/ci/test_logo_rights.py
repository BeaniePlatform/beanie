"""The v3 Beanie logo rollout, metadata rights, contrast, and NOTICE checks."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from tests.support.contrast import contrast, luminance
from tests.support.process import REPOSITORY

REPO = REPOSITORY
ASSETS_LOGO_DIR = REPO / "assets" / "logo"
ADMIN_STATIC_DIR = REPO / "beanie" / "platform" / "admin" / "static"
DOCS_ASSETS_DIR = REPO / "docs" / "assets"


@dataclass(frozen=True)
class CanonicalLogoSpec:
    viewbox: str
    sha256: str
    has_cuff_detail: bool
    wordmark_fill: str | None


CANONICAL_LOGOS: dict[str, CanonicalLogoSpec] = {
    "beanie-favicon.svg": CanonicalLogoSpec(
        viewbox="0 0 450 474",
        sha256=(
            "e31b431eaeb1cb6f6306a8bfc36a143088e410e7ddf3543c2a99087c86e37f94"
        ),
        has_cuff_detail=False,
        wordmark_fill=None,
    ),
    "beanie-icon.svg": CanonicalLogoSpec(
        viewbox="0 0 450 474",
        sha256=(
            "b4543c9212ff7dedf30deabf1651fc1cf186ffdcda0048ef09486cea02bd947a"
        ),
        has_cuff_detail=True,
        wordmark_fill=None,
    ),
    "beanie-logo-dark.svg": CanonicalLogoSpec(
        viewbox="0 0 1656 474",
        sha256=(
            "2f2ab80f7dda9024e79291eddfd7b326165ad6fbbfd9ad3ac6df8f23f53e27d0"
        ),
        has_cuff_detail=True,
        wordmark_fill="#FFFFFF",
    ),
    "beanie-logo-light.svg": CanonicalLogoSpec(
        viewbox="0 0 1656 474",
        sha256=(
            "4186cb5593d2262785fb0cbf93ee85f9b9ad4d8d646ec15a5901f73ca40b0233"
        ),
        has_cuff_detail=True,
        wordmark_fill="#0F1629",
    ),
}
ADMIN_LOGOS = (
    ADMIN_STATIC_DIR / "beanie-icon.svg",
    ADMIN_STATIC_DIR / "beanie-favicon.svg",
)
DOCS_LOGOS = (
    DOCS_ASSETS_DIR / "logo.svg",
    DOCS_ASSETS_DIR / "favicon.svg",
)
LEGACY_FILES = (
    ASSETS_LOGO_DIR / "logo.svg",
    ASSETS_LOGO_DIR / "white_bg.svg",
    ASSETS_LOGO_DIR / "with_text.svg",
    ADMIN_STATIC_DIR / "beanie-logo.svg",
    DOCS_ASSETS_DIR / "favicon.png",
)

DC = "{http://purl.org/dc/elements/1.1/}"
BRAND_RED = "#DE2826"
BASE_PALETTE = ("#DE2826", "#AC1E1B", "#7E1614")
CUFF_RING_COLOR = "#CE2624"
RIGHTS = (
    "Copyright (c) Roman Korolev. The Beanie name and logo are not licensed "
    "for use as trademarks."
)
CREATOR = "Roman Korolev"
NOTICE_SENTENCES = (
    "The Beanie logo (`beanie/platform/admin/static/beanie-icon.svg` and "
    "`beanie/platform/admin/static/beanie-favicon.svg`) is owned by "
    "Roman Korolev.",
    "The Beanie name and logo are not licensed for use as trademarks; "
    "BUSL-1.1 does not grant trademark rights.",
)


class _PictureTagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sources: list[dict[str, str]] = []
        self.images: list[dict[str, str]] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        mapping = {k.lower(): (v or "") for k, v in attrs}
        if tag.lower() == "source":
            self.sources.append(mapping)
        elif tag.lower() == "img":
            self.images.append(mapping)


def _read_lf(path: Path) -> str:
    return path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")


def _dc_texts(path: Path, tag: str) -> list[str]:
    root = ET.fromstring(path.read_bytes())
    return [(node.text or "").strip() for node in root.iter(DC + tag)]


def test_canonical_v3_logo_svgs_exist_with_brand_palette_and_viewbox() -> None:
    for name, spec in CANONICAL_LOGOS.items():
        path = ASSETS_LOGO_DIR / name
        assert path.is_file(), f"missing {path}"
        text = _read_lf(path)
        assert (
            hashlib.sha256(text.encode("utf-8")).hexdigest() == spec.sha256
        ), f"{name} sha256 mismatch"
        assert "#ff0a0a" not in text.lower(), f"{name} contains legacy #FF0A0A"
        for color in BASE_PALETTE:
            assert color in text, f"{name} missing {color}"

        root = ET.fromstring(path.read_bytes())
        assert root.attrib.get("viewBox") == spec.viewbox, name
        by_id = {
            node.attrib["id"]: node
            for node in root.iter()
            if "id" in node.attrib
        }
        for group_id in ("beanie-icon", "crown", "cuff", "badge"):
            assert group_id in by_id, f"{name} missing #{group_id}"

        if spec.has_cuff_detail:
            assert "cuff-clip" in by_id, f"{name} missing #cuff-clip"
            assert CUFF_RING_COLOR in text, f"{name} missing {CUFF_RING_COLOR}"
        else:
            assert "cuff-clip" not in by_id, f"{name} should be simplified"
            assert CUFF_RING_COLOR not in text, (
                f"{name} should not contain dashed ring {CUFF_RING_COLOR}"
            )

        if spec.wordmark_fill is not None:
            assert "wordmark" in by_id, f"{name} missing #wordmark"
            assert (
                by_id["wordmark"].attrib.get("fill") == spec.wordmark_fill
            ), name
        else:
            assert "wordmark" not in by_id, f"{name} should not have #wordmark"


def test_admin_and_docs_svgs_match_canonical_v3_assets() -> None:
    assert _read_lf(ADMIN_STATIC_DIR / "beanie-icon.svg") == _read_lf(
        ASSETS_LOGO_DIR / "beanie-icon.svg"
    )
    assert _read_lf(ADMIN_STATIC_DIR / "beanie-favicon.svg") == _read_lf(
        ASSETS_LOGO_DIR / "beanie-favicon.svg"
    )
    assert _read_lf(DOCS_ASSETS_DIR / "logo.svg") == _read_lf(
        ASSETS_LOGO_DIR / "beanie-icon.svg"
    )
    assert _read_lf(DOCS_ASSETS_DIR / "favicon.svg") == _read_lf(
        ASSETS_LOGO_DIR / "beanie-favicon.svg"
    )


def test_zero_legacy_neon_red_logo_files_remain() -> None:
    for legacy in LEGACY_FILES:
        assert not legacy.exists(), f"legacy logo file still present: {legacy}"
    for folder in (REPO / "assets", REPO / "beanie", REPO / "docs"):
        for svg in sorted(folder.rglob("*.svg")):
            text = _read_lf(svg).lower()
            assert "#ff0a0a" not in text, f"legacy #FF0A0A in {svg}"


def test_readme_uses_picture_dark_light_v3_logo_switcher() -> None:
    readme = _read_lf(REPO / "README.md")
    assert "white_bg.svg" not in readme
    match = re.search(
        r"<picture>(.*?)</picture>", readme, flags=re.IGNORECASE | re.DOTALL
    )
    assert match is not None, "README missing <picture>...</picture> block"

    collector = _PictureTagCollector()
    collector.feed(match.group(1))

    def _has_source(scheme: str, suffix: str) -> bool:
        pattern = re.compile(rf"\(\s*prefers-color-scheme:\s*{scheme}\s*\)")
        return any(
            pattern.search(src.get("media", ""))
            and src.get("srcset", "").endswith(suffix)
            for src in collector.sources
        )

    assert _has_source("dark", "assets/logo/beanie-logo-dark.svg"), (
        "README <picture> missing dark <source> for beanie-logo-dark.svg"
    )
    assert _has_source("light", "assets/logo/beanie-logo-light.svg"), (
        "README <picture> missing light <source> for beanie-logo-light.svg"
    )
    assert any(
        img.get("src", "").endswith("assets/logo/beanie-logo-light.svg")
        for img in collector.images
    ), "README <picture> missing fallback <img> for beanie-logo-light.svg"


def test_docs_config_and_dark_slate_contrast_match_v3_logo() -> None:
    config = _read_lf(REPO / "zensical.toml")
    parsed = tomllib.loads(config)
    theme = parsed["project"]["theme"]
    assert theme["logo"] == "assets/logo.svg"
    assert theme["favicon"] == "assets/favicon.svg"
    assert "favicon.png" not in config

    css = _read_lf(DOCS_ASSETS_DIR / "color_scheme.css")
    assert "#2e303e" not in css.lower()
    slate = re.search(
        r'\[data-md-color-scheme="slate"\][^{]*\{([^}]*)\}',
        css,
        flags=re.DOTALL,
    )
    assert slate is not None, 'missing [data-md-color-scheme="slate"] block'
    block = slate.group(1)
    primary = re.search(r"--md-primary-fg-color:\s*(#[0-9a-fA-F]{6})", block)
    bg = re.search(r"--md-default-bg-color:\s*(#[0-9a-fA-F]{6})", block)
    assert primary is not None, "missing --md-primary-fg-color in slate block"
    assert bg is not None, "missing --md-default-bg-color in slate block"
    for token_name, color in (
        ("--md-primary-fg-color", primary.group(1)),
        ("--md-default-bg-color", bg.group(1)),
    ):
        assert luminance(color) < 0.05, (
            f"{token_name} ({color}) must remain dark slate"
        )
        assert contrast(BRAND_RED, color) >= 3.0, (
            f"{token_name} ({color}) fails >=3:1 contrast against {BRAND_RED}"
        )


def test_all_v3_logo_files_carry_rights_and_creator_metadata() -> None:
    all_svgs = (
        *(ASSETS_LOGO_DIR / name for name in CANONICAL_LOGOS),
        *ADMIN_LOGOS,
        *DOCS_LOGOS,
    )
    for path in all_svgs:
        assert _dc_texts(path, "rights") == [RIGHTS], path
        assert _dc_texts(path, "creator") == [CREATOR], path
        assert _dc_texts(path, "license") == [], path
        text = _read_lf(path)
        assert "dc:license" not in text, path
        assert "all rights reserved" not in text.lower(), path


def test_vendored_manifest_records_admin_v3_logos_as_own() -> None:
    record = json.loads(
        (REPO / "third_party" / "vendored.json").read_text("utf-8")
    )
    by_path = {item["path"]: item for item in record["files"]}
    assert "beanie/platform/admin/static/beanie-logo.svg" not in by_path
    for rel in (
        "beanie/platform/admin/static/beanie-icon.svg",
        "beanie/platform/admin/static/beanie-favicon.svg",
    ):
        assert rel in by_path, rel
        assert by_path[rel]["kind"] == "own", rel


def test_notice_says_who_owns_the_logo_and_that_there_is_no_trademark_license() -> (
    None
):
    notice = " ".join((REPO / "NOTICE").read_text("utf-8").split())
    for sentence in NOTICE_SENTENCES:
        assert sentence in notice, sentence
