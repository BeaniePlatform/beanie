"""Contract, unit, and end-to-end tests for scripted Playwright docs screenshots.

Stage 1 scope covers the three walkthrough pages outside the Lane B parallel
boundary (`docs/batteries/admin.md`, `docs/frame/charts.md`, and
`docs/batteries/admin-notebook.md`) and `scripts/capture_doc_screenshots.py`.
Remaining admin subpages (`admin-data.md`, `admin-models.md`,
`admin-server.md`, `admin-assistant.md`) are handled in Stage 2 after Lane B
merges `admin-models.md`.

Verifies:
- `scripts/capture_doc_screenshots.py` exists, is importable, exposes typed
  deterministic seed data, screenshot specifications, strict PNG validation
  (signature, chunk CRCs, IDAT decompression, IEND, HiDPI dimensions, pixel
  luminance/color sampling), config validation with actionable `BeanieError`
  hints, and CLI error handling.
- End-to-end execution of the real Playwright capture pipeline for all 5
  walkthrough slugs against a real seeded local Beanie Admin app on
  `MONGODB_DSN` produces valid 2x HiDPI light and dark PNGs with distinct
  visual luminance, non-trivial rendered UI pixels, and cleans up its temporary
  MongoDB database.
- All required walkthrough screenshots exist under `docs/assets/screenshots/`
  as valid 2x HiDPI (`>= 2560x1600`) light/dark PNG pairs with distinct light
  vs dark luminance and real UI content.
- The Stage 1 walkthrough docs embed every screenshot pair using Zensical
  `#only-light` and `#only-dark` fragments with non-empty alt text and zero
  remaining `<!-- SCREENSHOT: ... -->` placeholders or orphan PNG files.
"""

from __future__ import annotations

import os
import re
import struct
import zlib
from pathlib import Path
from types import ModuleType

import pytest
from pymongo import MongoClient

from beanie.exceptions import BeanieError
from tests.support.process import REPOSITORY
from tests.support.process_state import loaded_script

pytestmark = pytest.mark.unit

ROOT = REPOSITORY
DOCS_DIR = ROOT / "docs"
SCREENSHOTS_DIR = DOCS_DIR / "assets" / "screenshots"
CAPTURE_SCRIPT = ROOT / "scripts" / "capture_doc_screenshots.py"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MIN_PNG_BYTES = 5_000
EXPECTED_VIEWPORT = (1280, 800)
EXPECTED_SCALE_FACTOR = 2
MIN_HIDPI_WIDTH = EXPECTED_VIEWPORT[0] * EXPECTED_SCALE_FACTOR
MIN_HIDPI_HEIGHT = EXPECTED_VIEWPORT[1] * EXPECTED_SCALE_FACTOR
MIN_LIGHT_LUMINANCE = 160.0
MAX_DARK_LUMINANCE = 95.0
MIN_THEME_LUMINANCE_DELTA = 80.0
MIN_DISTINCT_COLORS = 20

SCRIPT_EXPECTED_SLUGS: frozenset[str] = frozenset(
    {
        "admin-overview",
        "admin-inline-edit",
        "admin-document-drawer",
        "charts-analytics",
        "admin-notebook",
    }
)

EXPECTED_DOC_SLUGS: dict[str, tuple[str, ...]] = {
    "batteries/admin.md": (
        "admin-overview",
        "admin-inline-edit",
        "admin-document-drawer",
    ),
    "batteries/admin-data.md": (
        "admin-overview",
        "admin-document-drawer",
        "admin-inline-edit",
        "admin-visual-explain",
        "admin-query-update-rollback",
        "charts-analytics",
    ),
    "frame/charts.md": ("charts-analytics",),
    "batteries/admin-notebook.md": ("admin-notebook",),
}

ALL_EXPECTED_SLUGS: frozenset[str] = frozenset(
    slug for slugs in EXPECTED_DOC_SLUGS.values() for slug in slugs
)

MARKDOWN_IMAGE_RE = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<target>[^)]+)\)")
SCREENSHOT_PLACEHOLDER_RE = re.compile(r"<!--\s*SCREENSHOT:[^>]*-->")


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return (
        struct.pack(">I4s", len(data), chunk_type)
        + data
        + struct.pack(">I", crc)
    )


def _make_valid_png(
    width: int,
    height: int,
    *,
    compress_level: int = 1,
    gradient: bool = True,
    color_type: int = 2,
    extra_chunks: tuple[tuple[bytes, bytes], ...] = (),
) -> bytes:
    """Build a structurally valid 8-bit RGB/RGBA PNG with real CRCs."""
    bpp = 3 if color_type == 2 else 4
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    rows = bytearray()
    if gradient:
        base_row = bytearray(1 + width * bpp)
        base_row[0] = 0
        for x in range(width):
            offset = 1 + x * bpp
            base_row[offset] = (x * 7) % 256
            base_row[offset + 1] = (x * 13) % 256
            base_row[offset + 2] = (x * 19) % 256
            if bpp == 4:
                base_row[offset + 3] = 255
        row_bytes = bytes(base_row)
    else:
        pixel = b"\xf0\xf0\xf0" if bpp == 3 else b"\xf0\xf0\xf0\xff"
        row_bytes = b"\x00" + (pixel * width)
    for _ in range(height):
        rows.extend(row_bytes)
    idat_data = zlib.compress(bytes(rows), level=compress_level)
    chunks = [PNG_SIGNATURE, _png_chunk(b"IHDR", ihdr_data)]
    for chunk_type, chunk_data in extra_chunks:
        chunks.append(_png_chunk(chunk_type, chunk_data))
    chunks.append(_png_chunk(b"IDAT", idat_data))
    chunks.append(_png_chunk(b"IEND", b""))
    return b"".join(chunks)


def _assert_valid_hidpi_pair(
    mod: ModuleType,
    light_path: Path,
    dark_path: Path,
) -> None:
    light_info = mod.decode_png_bytes(light_path.read_bytes())
    dark_info = mod.decode_png_bytes(dark_path.read_bytes())

    assert light_info.width >= MIN_HIDPI_WIDTH, (
        f"{light_path.name} width {light_info.width} below HiDPI 2x "
        f"{MIN_HIDPI_WIDTH}"
    )
    assert light_info.height >= MIN_HIDPI_HEIGHT, (
        f"{light_path.name} height {light_info.height} below HiDPI 2x "
        f"{MIN_HIDPI_HEIGHT}"
    )
    assert dark_info.width >= MIN_HIDPI_WIDTH, (
        f"{dark_path.name} width {dark_info.width} below HiDPI 2x "
        f"{MIN_HIDPI_WIDTH}"
    )
    assert dark_info.height >= MIN_HIDPI_HEIGHT, (
        f"{dark_path.name} height {dark_info.height} below HiDPI 2x "
        f"{MIN_HIDPI_HEIGHT}"
    )
    assert light_info.distinct_colors >= MIN_DISTINCT_COLORS, (
        f"{light_path.name} has only {light_info.distinct_colors} distinct "
        "colors; expected real rendered UI content"
    )
    assert dark_info.distinct_colors >= MIN_DISTINCT_COLORS, (
        f"{dark_path.name} has only {dark_info.distinct_colors} distinct "
        "colors; expected real rendered UI content"
    )
    assert light_info.mean_luminance >= MIN_LIGHT_LUMINANCE, (
        f"{light_path.name} mean luminance {light_info.mean_luminance:.1f} is "
        f"too dark for a light-theme screenshot (expected >= {MIN_LIGHT_LUMINANCE})"
    )
    assert dark_info.mean_luminance <= MAX_DARK_LUMINANCE, (
        f"{dark_path.name} mean luminance {dark_info.mean_luminance:.1f} is "
        f"too bright for a dark-theme screenshot (expected <= {MAX_DARK_LUMINANCE})"
    )
    luma_delta = light_info.mean_luminance - dark_info.mean_luminance
    assert luma_delta >= MIN_THEME_LUMINANCE_DELTA, (
        f"{light_path.name} vs {dark_path.name} luminance delta "
        f"{luma_delta:.1f} below {MIN_THEME_LUMINANCE_DELTA}"
    )


def test_capture_script_exists_and_exposes_typed_specs_and_deterministic_seeds(
    tmp_path: Path,
) -> None:
    assert CAPTURE_SCRIPT.is_file(), f"missing {CAPTURE_SCRIPT}"
    with loaded_script("capture_doc_screenshots", CAPTURE_SCRIPT) as mod:
        assert issubclass(mod.ScreenshotCaptureError, BeanieError)
        assert mod.DEFAULT_VIEWPORT == EXPECTED_VIEWPORT
        assert mod.DEFAULT_DEVICE_SCALE_FACTOR == EXPECTED_SCALE_FACTOR

        specs = mod.SCREENSHOT_SPECS
        spec_slugs = {spec.slug for spec in specs}
        assert spec_slugs == SCRIPT_EXPECTED_SLUGS

        for spec in specs:
            doc_file = DOCS_DIR / spec.doc_rel_path
            assert doc_file.is_file(), (
                f"spec {spec.slug!r} points to missing doc {spec.doc_rel_path}"
            )
            assert spec.description.strip(), (
                f"spec {spec.slug!r} must have a non-empty description"
            )

        expected_files = mod.expected_screenshot_files(tmp_path)
        assert len(expected_files) == len(SCRIPT_EXPECTED_SLUGS) * 2
        expected_names = {path.name for path in expected_files}
        for slug in SCRIPT_EXPECTED_SLUGS:
            assert f"{slug}-light.png" in expected_names
            assert f"{slug}-dark.png" in expected_names

        subset = mod.expected_screenshot_files(
            tmp_path, slugs=["admin-overview"]
        )
        assert [path.name for path in subset] == [
            "admin-overview-light.png",
            "admin-overview-dark.png",
        ]

        seed_first = mod.build_seed_documents()
        seed_second = mod.build_seed_documents()
        assert seed_first == seed_second, "seed data must be deterministic"
        assert {"orders", "products", "customers"} <= set(seed_first)
        for coll_name in ("orders", "products", "customers"):
            assert len(seed_first[coll_name]) >= 3, (
                f"seed collection {coll_name!r} must have at least 3 documents"
            )


def test_capture_script_validates_png_and_config_errors_with_hints(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert CAPTURE_SCRIPT.is_file(), f"missing {CAPTURE_SCRIPT}"
    with loaded_script("capture_doc_screenshots", CAPTURE_SCRIPT) as mod:
        # Empty bytes rejected with message + actionable hint.
        with pytest.raises(mod.ScreenshotCaptureError) as empty_exc:
            mod.validate_png_bytes(b"")
        assert (
            "signature" in str(empty_exc.value).lower()
            or "png" in str(empty_exc.value).lower()
        )
        assert "png" in empty_exc.value.hint.lower()

        # Bad signature rejected.
        with pytest.raises(mod.ScreenshotCaptureError) as bad_sig:
            mod.validate_png_bytes(b"not a png" + b"\x00" * 6000)
        assert "signature" in str(bad_sig.value).lower()
        assert "png" in bad_sig.value.hint.lower()

        # Truncated PNG (< 24 bytes) rejected.
        with pytest.raises(mod.ScreenshotCaptureError) as truncated_exc:
            mod.validate_png_bytes(PNG_SIGNATURE + b"\x00" * 8)
        assert (
            "truncated" in str(truncated_exc.value).lower()
            or "small" in str(truncated_exc.value).lower()
        )
        assert truncated_exc.value.hint.strip()

        # Truncated chunk (declared length exceeds remaining bytes) rejected.
        truncated_chunk = (
            PNG_SIGNATURE + struct.pack(">I4s", 5000, b"IHDR") + b"\x00" * 20
        )
        with pytest.raises(mod.ScreenshotCaptureError) as trunc_chunk_exc:
            mod.validate_png_bytes(truncated_chunk)
        assert "truncated" in str(trunc_chunk_exc.value).lower()
        assert "playwright" in trunc_chunk_exc.value.hint.lower()

        # Non-IHDR first chunk rejected.
        non_ihdr = (
            PNG_SIGNATURE + _png_chunk(b"tEXt", b"hello") + b"\x00" * 6000
        )
        with pytest.raises(mod.ScreenshotCaptureError) as non_ihdr_exc:
            mod.validate_png_bytes(non_ihdr)
        assert "ihdr" in str(non_ihdr_exc.value).lower()
        assert "ihdr" in non_ihdr_exc.value.hint.lower() or "png" in (
            non_ihdr_exc.value.hint.lower()
        )

        # Bad IHDR length (!= 13) rejected.
        bad_ihdr_len = (
            PNG_SIGNATURE + _png_chunk(b"IHDR", b"\x00" * 10) + b"\x00" * 6000
        )
        with pytest.raises(mod.ScreenshotCaptureError) as bad_len_exc:
            mod.validate_png_bytes(bad_ihdr_len)
        assert "ihdr" in str(bad_len_exc.value).lower()
        assert "13" in str(bad_len_exc.value)
        assert bad_len_exc.value.hint.strip()

        # Structurally corrupt PNG (IHDR + zero padding, no IDAT/IEND/CRC) rejected.
        corrupt_no_idat = (
            PNG_SIGNATURE
            + struct.pack(
                ">I4sIIBBBBB",
                13,
                b"IHDR",
                MIN_HIDPI_WIDTH,
                MIN_HIDPI_HEIGHT,
                8,
                2,
                0,
                0,
                0,
            )
            + b"\x00" * 6000
        )
        with pytest.raises(mod.ScreenshotCaptureError) as corrupt_exc:
            mod.validate_png_bytes(corrupt_no_idat)
        corrupt_msg = str(corrupt_exc.value).lower()
        assert any(
            word in corrupt_msg for word in ("crc", "idat", "iend", "corrupt")
        )
        assert "playwright" in corrupt_exc.value.hint.lower() or "png" in (
            corrupt_exc.value.hint.lower()
        )

        # Valid IHDR followed by EOF (missing IDAT & IEND) rejected.
        ihdr_only = PNG_SIGNATURE + _png_chunk(
            b"IHDR",
            struct.pack(
                ">IIBBBBB", MIN_HIDPI_WIDTH, MIN_HIDPI_HEIGHT, 8, 2, 0, 0, 0
            ),
        )
        with pytest.raises(mod.ScreenshotCaptureError) as missing_idat_exc:
            mod.validate_png_bytes(ihdr_only, min_bytes=1)
        assert "idat" in str(missing_idat_exc.value).lower()
        assert "playwright" in missing_idat_exc.value.hint.lower()

        # Valid IHDR + IDAT without IEND rejected.
        no_iend = (
            PNG_SIGNATURE
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(b"\x00" * (4 * (1 + 12))))
        )
        with pytest.raises(mod.ScreenshotCaptureError) as missing_iend_exc:
            mod.validate_png_bytes(
                no_iend, min_bytes=1, min_width=1, min_height=1
            )
        assert "iend" in str(missing_iend_exc.value).lower()
        assert "playwright" in missing_iend_exc.value.hint.lower()

        # Unsupported bit_depth / color_type rejected.
        bad_format = (
            PNG_SIGNATURE
            + _png_chunk(
                b"IHDR", struct.pack(">IIBBBBB", 4, 4, 16, 0, 0, 0, 0)
            )
            + _png_chunk(b"IDAT", zlib.compress(b"\x00" * 16))
            + _png_chunk(b"IEND", b"")
        )
        with pytest.raises(mod.ScreenshotCaptureError) as bad_fmt_exc:
            mod.validate_png_bytes(
                bad_format, min_bytes=1, min_width=1, min_height=1
            )
        assert "unsupported" in str(bad_fmt_exc.value).lower()
        assert "rgb" in bad_fmt_exc.value.hint.lower()

        # Corrupt zlib stream inside IDAT rejected.
        bad_zlib = (
            PNG_SIGNATURE
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + _png_chunk(b"IDAT", b"not-valid-zlib")
            + _png_chunk(b"IEND", b"")
        )
        with pytest.raises(mod.ScreenshotCaptureError) as bad_zlib_exc:
            mod.validate_png_bytes(
                bad_zlib, min_bytes=1, min_width=1, min_height=1
            )
        assert "zlib" in str(bad_zlib_exc.value).lower()
        assert "playwright" in bad_zlib_exc.value.hint.lower()

        # Decompressed size mismatch rejected.
        bad_size = (
            PNG_SIGNATURE
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(b"\x00" * 5))
            + _png_chunk(b"IEND", b"")
        )
        with pytest.raises(mod.ScreenshotCaptureError) as bad_size_exc:
            mod.validate_png_bytes(
                bad_size, min_bytes=1, min_width=1, min_height=1
            )
        assert "decompressed" in str(bad_size_exc.value).lower()
        assert "playwright" in bad_size_exc.value.hint.lower()

        # Valid 2560x1600 PNG below MIN_PNG_BYTES rejected.
        tiny_valid_png = _make_valid_png(
            MIN_HIDPI_WIDTH,
            MIN_HIDPI_HEIGHT,
            compress_level=9,
            gradient=False,
        )
        with pytest.raises(mod.ScreenshotCaptureError) as small_bytes_exc:
            mod.validate_png_bytes(
                tiny_valid_png, min_bytes=len(tiny_valid_png) + 100
            )
        assert "bytes" in str(small_bytes_exc.value).lower()
        assert small_bytes_exc.value.hint.strip()

        # Undersized dimensions (both, short height, short width) rejected.
        for bad_w, bad_h in (
            (100, 100),
            (MIN_HIDPI_WIDTH, 400),
            (800, MIN_HIDPI_HEIGHT),
        ):
            small_dim_png = _make_valid_png(bad_w, bad_h, gradient=True)
            with pytest.raises(mod.ScreenshotCaptureError) as dim_exc:
                mod.validate_png_bytes(small_dim_png, min_bytes=1)
            assert f"{bad_w}x{bad_h}" in str(dim_exc.value)
            assert "viewport" in dim_exc.value.hint.lower() or "scale" in (
                dim_exc.value.hint.lower()
            )

        # Real valid HiDPI PNG with ancillary tEXt chunk accepted (RGB & RGBA).
        good_png = _make_valid_png(
            MIN_HIDPI_WIDTH,
            MIN_HIDPI_HEIGHT,
            gradient=True,
            extra_chunks=((b"tEXt", b"Software\x00Beanie"),),
        )
        assert mod.validate_png_bytes(good_png) == (
            MIN_HIDPI_WIDTH,
            MIN_HIDPI_HEIGHT,
        )
        rgba_png = _make_valid_png(
            16, 16, gradient=True, color_type=6, compress_level=1
        )
        rgba_info = mod.decode_png_bytes(
            rgba_png, min_bytes=1, min_width=1, min_height=1, sample_rows=16
        )
        assert rgba_info.width == 16
        assert rgba_info.height == 16

        # Flipping a CRC byte on an otherwise valid PNG fails on CRC check.
        bad_crc_png = bytearray(good_png)
        bad_crc_png[29] ^= 0xFF
        with pytest.raises(mod.ScreenshotCaptureError) as bad_crc_exc:
            mod.validate_png_bytes(bytes(bad_crc_png))
        assert "crc" in str(bad_crc_exc.value).lower()
        assert "playwright" in bad_crc_exc.value.hint.lower()

        # Unfilter helper handles all 5 PNG filter types and rejects unknown.
        prev = bytearray([10, 20, 30, 40, 50, 60])
        raw = memoryview(bytes([1, 2, 3, 4, 5, 6]))
        for ftype in (0, 1, 2, 3, 4):
            assert len(mod._unfilter_row(ftype, raw, prev, 3)) == 6
        assert mod._paeth(10, 20, 30) == 10
        assert mod._paeth(10, 20, 0) == 20
        assert mod._paeth(30, 10, 20) == 20
        with pytest.raises(mod.ScreenshotCaptureError) as bad_filter_exc:
            mod._unfilter_row(99, raw, prev, 3)
        assert "99" in str(bad_filter_exc.value)
        assert "playwright" in bad_filter_exc.value.hint.lower()

        # Server readiness wait helper covers early-exit and timeout errors.
        with pytest.raises(mod.ScreenshotCaptureError) as exited_exc:
            mod._wait_for_server_ready(
                lambda: False,
                lambda: False,
                timeout_seconds=1.0,
                poll_interval=0.0,
            )
        assert "exited" in str(exited_exc.value).lower()
        assert "MONGODB_DSN" in exited_exc.value.hint

        with pytest.raises(mod.ScreenshotCaptureError) as timeout_exc:
            mod._wait_for_server_ready(
                lambda: False,
                lambda: True,
                timeout_seconds=0.0,
                poll_interval=0.0,
            )
        assert "timed out" in str(timeout_exc.value).lower()
        assert "MONGODB_DSN" in timeout_exc.value.hint

        # CaptureConfig validation (valid + invalid edge cases).
        valid_cfg = mod.CaptureConfig(output_dir=tmp_path)
        assert valid_cfg.viewport_width == EXPECTED_VIEWPORT[0]
        assert valid_cfg.viewport_height == EXPECTED_VIEWPORT[1]
        assert valid_cfg.device_scale_factor == EXPECTED_SCALE_FACTOR

        # Non-existent output_dir path is allowed (created on capture).
        new_dir_cfg = mod.CaptureConfig(output_dir=tmp_path / "new-subdir")
        assert new_dir_cfg.output_dir == tmp_path / "new-subdir"

        for bad_width in (0, -100):
            with pytest.raises(mod.ScreenshotCaptureError) as bw_exc:
                mod.CaptureConfig(
                    output_dir=tmp_path,
                    viewport_width=bad_width,
                    viewport_height=800,
                    device_scale_factor=2,
                )
            assert "viewport_width" in str(bw_exc.value)
            assert "positive" in bw_exc.value.hint.lower()

        for bad_height in (0, -100):
            with pytest.raises(mod.ScreenshotCaptureError) as bh_exc:
                mod.CaptureConfig(
                    output_dir=tmp_path,
                    viewport_width=1280,
                    viewport_height=bad_height,
                    device_scale_factor=2,
                )
            assert "viewport_height" in str(bh_exc.value)
            assert "positive" in bh_exc.value.hint.lower()

        for bad_scale in (0, -1):
            with pytest.raises(mod.ScreenshotCaptureError) as bs_exc:
                mod.CaptureConfig(
                    output_dir=tmp_path,
                    viewport_width=1280,
                    viewport_height=800,
                    device_scale_factor=bad_scale,
                )
            assert "device_scale_factor" in str(bs_exc.value)
            assert "positive" in bs_exc.value.hint.lower()

        with pytest.raises(mod.ScreenshotCaptureError) as empty_themes_exc:
            mod.CaptureConfig(output_dir=tmp_path, themes=())
        assert "themes" in str(empty_themes_exc.value).lower()
        assert "Theme.LIGHT" in empty_themes_exc.value.hint

        not_a_dir = tmp_path / "regular-file.txt"
        not_a_dir.write_text("file", encoding="utf-8")
        with pytest.raises(mod.ScreenshotCaptureError) as bad_dir_exc:
            mod.CaptureConfig(output_dir=not_a_dir)
        assert str(not_a_dir) in str(bad_dir_exc.value)
        assert "directory" in bad_dir_exc.value.hint.lower()

        # CLI --list prints all expected slugs.
        rc_list = mod.main(["--list"])
        assert rc_list == 0
        list_out = capsys.readouterr().out
        for slug in SCRIPT_EXPECTED_SLUGS:
            assert slug in list_out

        # CLI --only with unknown slug fails with guidance.
        rc_bad = mod.main(["--only", "nonexistent-screen"])
        assert rc_bad != 0
        err_out = capsys.readouterr().err
        assert "nonexistent-screen" in err_out
        assert "--list" in err_out
        assert "hint" in err_out.lower()

        # Missing DSN in both CLI and environment fails loudly with hint.
        with pytest.raises(mod.ScreenshotCaptureError) as no_dsn_exc:
            mod.resolve_dsn(None, {})
        assert "MONGODB_DSN" in str(no_dsn_exc.value)
        assert "--dsn" in no_dsn_exc.value.hint

        rc_empty_dsn = mod.main(
            [
                "--dsn",
                "",
                "--output-dir",
                str(tmp_path),
                "--only",
                "admin-overview",
            ]
        )
        assert rc_empty_dsn != 0
        no_dsn_err = capsys.readouterr().err
        assert "MONGODB_DSN" in no_dsn_err or "--dsn" in no_dsn_err
        assert "hint" in no_dsn_err.lower()


def test_capture_pipeline_renders_real_light_and_dark_screenshots_end_to_end(
    tmp_path: Path,
) -> None:
    """Run the real Playwright pipeline for all 5 slugs against a seeded app."""
    pytest.importorskip("playwright.sync_api")
    assert CAPTURE_SCRIPT.is_file(), f"missing {CAPTURE_SCRIPT}"
    dsn = os.environ.get("MONGODB_DSN")
    if not dsn:
        pytest.skip(
            "MONGODB_DSN is required for end-to-end screenshot capture"
        )

    client: MongoClient[dict[str, object]] = MongoClient(dsn)
    try:
        dbs_before = set(client.list_database_names())
        with loaded_script("capture_doc_screenshots", CAPTURE_SCRIPT) as mod:
            rc = mod.main(
                [
                    "--dsn",
                    dsn,
                    "--output-dir",
                    str(tmp_path),
                ]
            )
            assert rc == 0

            expected = sorted(
                f"{slug}-{theme}.png"
                for slug in SCRIPT_EXPECTED_SLUGS
                for theme in ("light", "dark")
            )
            produced = sorted(path.name for path in tmp_path.glob("*.png"))
            assert produced == expected

            for slug in sorted(SCRIPT_EXPECTED_SLUGS):
                _assert_valid_hidpi_pair(
                    mod,
                    tmp_path / f"{slug}-light.png",
                    tmp_path / f"{slug}-dark.png",
                )

        dbs_after = set(client.list_database_names())
        leaked_dbs = sorted(
            name
            for name in dbs_after - dbs_before
            if name.startswith(mod.TEMP_DB_PREFIX)
        )
        assert not leaked_dbs, (
            f"capture pipeline leaked temporary MongoDB databases: {leaked_dbs}"
        )
    finally:
        client.close()


def test_screenshot_png_pairs_exist_are_valid_hidpi_and_theme_distinct() -> (
    None
):
    assert CAPTURE_SCRIPT.is_file(), f"missing {CAPTURE_SCRIPT}"
    assert SCREENSHOTS_DIR.is_dir(), (
        f"missing screenshots directory: {SCREENSHOTS_DIR}"
    )

    png_files = sorted(SCREENSHOTS_DIR.glob("*.png"))
    actual_names = {path.name for path in png_files}
    expected_names = {
        f"{slug}-{theme}.png"
        for slug in ALL_EXPECTED_SLUGS
        for theme in ("light", "dark")
    }
    assert actual_names == expected_names, (
        f"screenshots mismatch in {SCREENSHOTS_DIR}: "
        f"missing={sorted(expected_names - actual_names)}, "
        f"unexpected={sorted(actual_names - expected_names)}"
    )

    with loaded_script("capture_doc_screenshots", CAPTURE_SCRIPT) as mod:
        for slug in sorted(ALL_EXPECTED_SLUGS):
            _assert_valid_hidpi_pair(
                mod,
                SCREENSHOTS_DIR / f"{slug}-light.png",
                SCREENSHOTS_DIR / f"{slug}-dark.png",
            )


def test_walkthrough_docs_embed_light_and_dark_screenshot_pairs() -> None:
    referenced_files: set[Path] = set()

    for rel_doc, expected_slugs in EXPECTED_DOC_SLUGS.items():
        doc_path = DOCS_DIR / rel_doc
        assert doc_path.is_file(), f"missing walkthrough doc: {doc_path}"
        content = doc_path.read_text(encoding="utf-8")

        placeholders = SCREENSHOT_PLACEHOLDER_RE.findall(content)
        assert not placeholders, (
            f"{rel_doc} still has unreplaced screenshot placeholders: "
            f"{placeholders}"
        )

        seen_pairs: dict[str, set[str]] = {}
        for match in MARKDOWN_IMAGE_RE.finditer(content):
            alt = match.group("alt").strip()
            target = match.group("target").strip()
            if "assets/screenshots/" not in target:
                continue

            assert alt, (
                f"{rel_doc}: screenshot image {target!r} needs alt text"
            )
            assert "#" in target, (
                f"{rel_doc}: screenshot {target!r} must include "
                "#only-light or #only-dark fragment"
            )
            rel_img, fragment = target.split("#", 1)
            assert fragment in {"only-light", "only-dark"}, (
                f"{rel_doc}: unexpected fragment #{fragment} on {target!r}"
            )

            resolved = (doc_path.parent / rel_img).resolve()
            assert resolved.is_relative_to(SCREENSHOTS_DIR.resolve()), (
                f"{rel_doc}: screenshot {target!r} must live under "
                "docs/assets/screenshots/"
            )
            assert resolved.is_file(), (
                f"{rel_doc}: referenced screenshot does not exist: {resolved}"
            )
            referenced_files.add(resolved)

            expected_suffix = (
                "-light.png" if fragment == "only-light" else "-dark.png"
            )
            assert resolved.name.endswith(expected_suffix), (
                f"{rel_doc}: fragment #{fragment} does not match filename "
                f"{resolved.name!r}"
            )
            slug = resolved.name[: -len(expected_suffix)]
            seen_pairs.setdefault(slug, set()).add(fragment)

        for slug in expected_slugs:
            assert seen_pairs.get(slug) == {"only-light", "only-dark"}, (
                f"{rel_doc}: expected both #only-light and #only-dark for "
                f"{slug!r}, got {seen_pairs.get(slug)!r}"
            )

    disk_files = {path.resolve() for path in SCREENSHOTS_DIR.glob("*.png")}
    assert referenced_files == disk_files, (
        "every PNG under docs/assets/screenshots/ must be referenced by a "
        f"walkthrough doc; unreferenced={sorted(p.name for p in disk_files - referenced_files)}"
    )
