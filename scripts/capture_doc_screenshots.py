"""Capture deterministic light and dark Playwright screenshots for Beanie docs.

Starts a real local Beanie Admin FastAPI application backed by a temporary
MongoDB database seeded with deterministic Orders, Products, and Customers
documents, drives real Playwright Chromium at 2x HiDPI desktop resolution,
validates every captured PNG, and cleans up the temporary database and server.

Usage:
    python scripts/capture_doc_screenshots.py --list
    MONGODB_DSN="mongodb://127.0.0.1:27611/?directConnection=true" \
        python scripts/capture_doc_screenshots.py
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import struct
import sys
import tempfile
import threading
import time
import uuid
import zlib
from collections.abc import (
    AsyncIterator,
    Callable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import uvicorn
from bson import ObjectId
from fastapi import FastAPI
from pymongo import AsyncMongoClient, MongoClient

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Page

from beanie import Document, init_beanie
from beanie.exceptions import BeanieError
from beanie.platform.admin import (
    AdminConfig,
    NotebookMode,
    admin_lifespan,
    create_admin_app,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = ROOT / "docs" / "assets" / "screenshots"
DEFAULT_VIEWPORT: tuple[int, int] = (1280, 800)
DEFAULT_DEVICE_SCALE_FACTOR = 2
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MIN_PNG_BYTES = 5_000
TEMP_DB_PREFIX = "beanie_docs_shots_"


class Theme(StrEnum):
    """Supported visual themes for documentation screenshots."""

    LIGHT = "light"
    DARK = "dark"


class ScreenshotCaptureError(BeanieError):
    """Raised when screenshot configuration, capture, or PNG validation fails."""

    @property
    def hint(self) -> str:
        """Actionable remediation hint for this screenshot capture error."""
        return self.beanie_hint or ""


@dataclass(frozen=True)
class ScreenshotSpec:
    """Metadata describing one documentation walkthrough screenshot."""

    slug: str
    doc_rel_path: str
    description: str


@dataclass(frozen=True)
class DecodedPngInfo:
    """Validated dimensions and sampled pixel statistics for a PNG image."""

    width: int
    height: int
    mean_luminance: float
    distinct_colors: int


SCREENSHOT_SPECS: tuple[ScreenshotSpec, ...] = (
    ScreenshotSpec(
        slug="admin-overview",
        doc_rel_path="batteries/admin.md",
        description="Admin panel overview and collections list",
    ),
    ScreenshotSpec(
        slug="admin-inline-edit",
        doc_rel_path="batteries/admin.md",
        description="Collection browse view with inline edit highlight and save bar",
    ),
    ScreenshotSpec(
        slug="admin-document-drawer",
        doc_rel_path="batteries/admin.md",
        description="Document detail view with Duplicate/Create dialog open",
    ),
    ScreenshotSpec(
        slug="charts-analytics",
        doc_rel_path="frame/charts.md",
        description="Frame analysis and visual chart view over seeded orders",
    ),
    ScreenshotSpec(
        slug="admin-notebook",
        doc_rel_path="batteries/admin-notebook.md",
        description="Admin notebook view with executed Beanie and chart output",
    ),
)

_SPEC_BY_SLUG: dict[str, ScreenshotSpec] = {
    spec.slug: spec for spec in SCREENSHOT_SPECS
}


@dataclass(frozen=True)
class CaptureConfig:
    """Validated settings for capturing documentation screenshots."""

    output_dir: Path = DEFAULT_OUTPUT_DIR
    viewport_width: int = DEFAULT_VIEWPORT[0]
    viewport_height: int = DEFAULT_VIEWPORT[1]
    device_scale_factor: int = DEFAULT_DEVICE_SCALE_FACTOR
    themes: tuple[Theme, ...] = (Theme.LIGHT, Theme.DARK)

    def __post_init__(self) -> None:
        if self.viewport_width <= 0:
            raise ScreenshotCaptureError(
                f"viewport_width must be positive, got {self.viewport_width}",
                hint="Pass a positive integer width in pixels, for example 1280.",
            )
        if self.viewport_height <= 0:
            raise ScreenshotCaptureError(
                f"viewport_height must be positive, got {self.viewport_height}",
                hint="Pass a positive integer height in pixels, for example 800.",
            )
        if self.device_scale_factor <= 0:
            raise ScreenshotCaptureError(
                "device_scale_factor must be positive, "
                f"got {self.device_scale_factor}",
                hint="Pass a positive integer scale factor, for example 2.",
            )
        if self.output_dir.exists() and not self.output_dir.is_dir():
            raise ScreenshotCaptureError(
                f"output_dir is not a directory: {self.output_dir}",
                hint="Pass a directory path where PNG screenshots can be written.",
            )
        if not self.themes:
            raise ScreenshotCaptureError(
                "themes must contain at least one theme",
                hint="Use Theme.LIGHT and/or Theme.DARK.",
            )


class Customer(Document):
    """Sample customer document for documentation screenshots."""

    name: str
    email: str
    tier: str
    region: str
    joined_at: datetime

    class Settings:
        name = "customers"


class Product(Document):
    """Sample product catalog document for documentation screenshots."""

    sku: str
    title: str
    category: str
    price: float
    in_stock: int

    class Settings:
        name = "products"


class Order(Document):
    """Sample order document for documentation screenshots."""

    order_number: str
    customer_name: str
    region: str
    status: str
    total: float
    items_count: int
    placed_at: datetime
    notes: str

    class Settings:
        name = "orders"


def expected_screenshot_files(
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    slugs: Sequence[str] | None = None,
) -> tuple[Path, ...]:
    """Return all deterministic `*-light.png` and `*-dark.png` target paths."""
    selected = _resolve_specs(slugs)
    return tuple(
        output_dir / f"{spec.slug}-{theme.value}.png"
        for spec in selected
        for theme in (Theme.LIGHT, Theme.DARK)
    )


def _resolve_specs(slugs: Sequence[str] | None) -> tuple[ScreenshotSpec, ...]:
    if not slugs:
        return SCREENSHOT_SPECS
    resolved: list[ScreenshotSpec] = []
    for slug in slugs:
        spec = _SPEC_BY_SLUG.get(slug)
        if spec is None:
            valid = ", ".join(s.slug for s in SCREENSHOT_SPECS)
            raise ScreenshotCaptureError(
                f"Unknown screenshot slug: {slug!r}",
                hint=f"Run with --list to see valid slugs ({valid}).",
            )
        resolved.append(spec)
    return tuple(resolved)


def resolve_dsn(
    cli_dsn: str | None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the MongoDB DSN from CLI flag or environment variable."""
    source = os.environ if env is None else env
    raw = cli_dsn if cli_dsn is not None else source.get("MONGODB_DSN", "")
    dsn = raw.strip()
    if not dsn:
        raise ScreenshotCaptureError(
            "Missing MongoDB connection string (MONGODB_DSN is not set)",
            hint="Pass --dsn <mongodb-uri> or set the MONGODB_DSN environment variable.",
        )
    return dsn


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter_row(
    filter_type: int,
    raw_row: memoryview,
    prev_row: bytearray,
    bpp: int,
) -> bytearray:
    row_len = len(raw_row)
    out = bytearray(row_len)
    if filter_type == 0:
        out[:] = raw_row
    elif filter_type == 1:
        for i in range(row_len):
            left = out[i - bpp] if i >= bpp else 0
            out[i] = (raw_row[i] + left) & 0xFF
    elif filter_type == 2:
        for i in range(row_len):
            out[i] = (raw_row[i] + prev_row[i]) & 0xFF
    elif filter_type == 3:
        for i in range(row_len):
            left = out[i - bpp] if i >= bpp else 0
            out[i] = (raw_row[i] + ((left + prev_row[i]) >> 1)) & 0xFF
    elif filter_type == 4:
        for i in range(row_len):
            left = out[i - bpp] if i >= bpp else 0
            up = prev_row[i]
            up_left = prev_row[i - bpp] if i >= bpp else 0
            out[i] = (raw_row[i] + _paeth(left, up, up_left)) & 0xFF
    else:
        raise ScreenshotCaptureError(
            f"Unsupported PNG scanline filter type: {filter_type}",
            hint="Re-capture the screenshot with Playwright to produce a standard PNG.",
        )
    return out


def _sample_pixel_stats(
    decompressed: bytes,
    width: int,
    height: int,
    bpp: int,
    sample_rows: int,
) -> tuple[float, int]:
    view = memoryview(decompressed)
    stride = width * bpp
    prev_row = bytearray(stride)
    rows_to_scan = min(height, sample_rows)
    luma_sum = 0.0
    pixel_count = 0
    colors: set[tuple[int, int, int]] = set()
    step = 4

    for row_idx in range(rows_to_scan):
        row_start = row_idx * (1 + stride)
        filter_type = view[row_start]
        raw_row = view[row_start + 1 : row_start + 1 + stride]
        unfiltered = _unfilter_row(filter_type, raw_row, prev_row, bpp)
        prev_row = unfiltered
        for x in range(0, width, step):
            px = x * bpp
            r = unfiltered[px]
            g = unfiltered[px + 1]
            b = unfiltered[px + 2]
            luma_sum += 0.2126 * r + 0.7152 * g + 0.0722 * b
            pixel_count += 1
            if len(colors) < 512:
                colors.add((r, g, b))

    return luma_sum / pixel_count, len(colors)


def decode_png_bytes(
    data: bytes,
    *,
    min_bytes: int = MIN_PNG_BYTES,
    min_width: int = DEFAULT_VIEWPORT[0] * DEFAULT_DEVICE_SCALE_FACTOR,
    min_height: int = DEFAULT_VIEWPORT[1] * DEFAULT_DEVICE_SCALE_FACTOR,
    sample_rows: int = 320,
) -> DecodedPngInfo:
    """Validate full PNG structure (CRCs, IDAT zlib, IEND) and sample pixels."""
    if len(data) < 8 or data[:8] != PNG_SIGNATURE:
        raise ScreenshotCaptureError(
            "Invalid PNG signature in screenshot bytes",
            hint="Ensure Playwright captured a valid PNG image buffer.",
        )
    if len(data) < 24:
        raise ScreenshotCaptureError(
            f"Truncated PNG buffer ({len(data)} bytes)",
            hint="Ensure the screenshot PNG was completely written before validation.",
        )

    pos = 8
    width = 0
    height = 0
    bit_depth = 0
    color_type = 0
    idat_chunks: list[bytes] = []
    saw_ihdr = False
    saw_iend = False

    while pos + 12 <= len(data):
        length, chunk_type = struct.unpack(">I4s", data[pos : pos + 8])
        pos += 8
        chunk_end = pos + length
        if chunk_end + 4 > len(data):
            raise ScreenshotCaptureError(
                f"Corrupt PNG: chunk {chunk_type!r} is truncated",
                hint="Re-capture the screenshot with Playwright.",
            )
        chunk_data = data[pos:chunk_end]
        (stored_crc,) = struct.unpack(">I", data[chunk_end : chunk_end + 4])
        computed_crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
        if computed_crc != stored_crc:
            raise ScreenshotCaptureError(
                f"Corrupt PNG: invalid CRC in chunk {chunk_type!r}",
                hint="Re-capture the screenshot with Playwright to produce a valid PNG.",
            )
        pos = chunk_end + 4

        if not saw_ihdr:
            if chunk_type != b"IHDR":
                raise ScreenshotCaptureError(
                    f"Invalid PNG: first chunk must be IHDR, got {chunk_type!r}",
                    hint="Provide a standard PNG file starting with an IHDR chunk.",
                )
            if length != 13:
                raise ScreenshotCaptureError(
                    f"Invalid PNG: IHDR chunk length must be 13, got {length}",
                    hint="Provide a standard PNG file with a 13-byte IHDR chunk.",
                )
            width, height, bit_depth, color_type, _, _, _ = struct.unpack(
                ">IIBBBBB", chunk_data
            )
            saw_ihdr = True
        elif chunk_type == b"IDAT":
            idat_chunks.append(chunk_data)
        elif chunk_type == b"IEND":
            saw_iend = True
            break

    if not idat_chunks or not saw_iend:
        raise ScreenshotCaptureError(
            "Corrupt PNG: missing required IDAT or IEND chunks",
            hint="Re-capture the screenshot with Playwright so all PNG chunks are intact.",
        )
    if bit_depth != 8 or color_type not in {2, 6}:
        raise ScreenshotCaptureError(
            f"Unsupported PNG format (bit_depth={bit_depth}, color_type={color_type})",
            hint="Capture 8-bit RGB or RGBA PNG screenshots with Playwright.",
        )

    try:
        decompressed = zlib.decompress(b"".join(idat_chunks))
    except zlib.error as exc:
        raise ScreenshotCaptureError(
            f"Corrupt PNG: IDAT zlib decompression failed: {exc}",
            hint="Re-capture the screenshot with Playwright to produce a valid PNG.",
        ) from exc

    bpp = 3 if color_type == 2 else 4
    expected_raw_bytes = height * (1 + width * bpp)
    if len(decompressed) != expected_raw_bytes:
        raise ScreenshotCaptureError(
            f"Corrupt PNG: decompressed size {len(decompressed)} does not match "
            f"{width}x{height} image",
            hint="Re-capture the screenshot with Playwright to produce a valid PNG.",
        )
    if len(data) < min_bytes:
        raise ScreenshotCaptureError(
            f"PNG size {len(data)} bytes is below minimum {min_bytes} bytes",
            hint="Wait for the page content to render before taking the screenshot.",
        )
    if width < min_width or height < min_height:
        raise ScreenshotCaptureError(
            f"PNG dimensions {width}x{height} are below minimum "
            f"{min_width}x{min_height}",
            hint="Configure a desktop viewport (1280x800) with device_scale_factor=2.",
        )

    if sample_rows > 0:
        mean_luma, distinct_colors = _sample_pixel_stats(
            decompressed, width, height, bpp, sample_rows
        )
    else:
        mean_luma, distinct_colors = 0.0, 0

    return DecodedPngInfo(
        width=width,
        height=height,
        mean_luminance=mean_luma,
        distinct_colors=distinct_colors,
    )


def validate_png_bytes(
    data: bytes,
    *,
    min_bytes: int = MIN_PNG_BYTES,
    min_width: int = DEFAULT_VIEWPORT[0] * DEFAULT_DEVICE_SCALE_FACTOR,
    min_height: int = DEFAULT_VIEWPORT[1] * DEFAULT_DEVICE_SCALE_FACTOR,
) -> tuple[int, int]:
    """Verify full PNG structure and HiDPI dimensions, returning `(width, height)`."""
    info = decode_png_bytes(
        data,
        min_bytes=min_bytes,
        min_width=min_width,
        min_height=min_height,
        sample_rows=0,
    )
    return info.width, info.height


def build_seed_documents() -> dict[str, list[dict[str, Any]]]:
    """Return deterministic, realistic sample documents for screenshots."""
    customers: list[dict[str, Any]] = [
        {
            "_id": ObjectId("67c2a0000000000000000101"),
            "name": "Elena Vance",
            "email": "elena@northwind.example",
            "tier": "enterprise",
            "region": "North",
            "joined_at": datetime(2025, 11, 4, 9, 30, tzinfo=UTC),
        },
        {
            "_id": ObjectId("67c2a0000000000000000102"),
            "name": "Marcus Chen",
            "email": "marcus@pacificlabs.example",
            "tier": "growth",
            "region": "West",
            "joined_at": datetime(2025, 12, 12, 14, 15, tzinfo=UTC),
        },
        {
            "_id": ObjectId("67c2a0000000000000000103"),
            "name": "Priya Nair",
            "email": "priya@sunbelt.example",
            "tier": "enterprise",
            "region": "South",
            "joined_at": datetime(2026, 1, 18, 11, 0, tzinfo=UTC),
        },
        {
            "_id": ObjectId("67c2a0000000000000000104"),
            "name": "Tomasz Kowalski",
            "email": "tomasz@balticdata.example",
            "tier": "starter",
            "region": "East",
            "joined_at": datetime(2026, 2, 2, 16, 45, tzinfo=UTC),
        },
    ]

    products: list[dict[str, Any]] = [
        {
            "_id": ObjectId("67c2a0000000000000000201"),
            "sku": "BN-CORE-01",
            "title": "Beanie Cluster Node",
            "category": "infrastructure",
            "price": 240.0,
            "in_stock": 42,
        },
        {
            "_id": ObjectId("67c2a0000000000000000202"),
            "sku": "BN-ANLY-02",
            "title": "Frame Analytics Pack",
            "category": "analytics",
            "price": 180.0,
            "in_stock": 65,
        },
        {
            "_id": ObjectId("67c2a0000000000000000203"),
            "sku": "BN-NOTE-03",
            "title": "Notebook Workspace Seat",
            "category": "notebooks",
            "price": 95.0,
            "in_stock": 120,
        },
        {
            "_id": ObjectId("67c2a0000000000000000204"),
            "sku": "BN-AUDIT-04",
            "title": "Audit Vault Archive",
            "category": "security",
            "price": 310.0,
            "in_stock": 18,
        },
    ]

    orders: list[dict[str, Any]] = [
        {
            "_id": ObjectId("67c2a0000000000000000301"),
            "order_number": "ORD-2026-1001",
            "customer_name": "Elena Vance",
            "region": "North",
            "status": "paid",
            "total": 1420.0,
            "items_count": 4,
            "placed_at": datetime(2026, 3, 1, 10, 15, tzinfo=UTC),
            "notes": "Priority renewal for Q1 analytics cluster",
        },
        {
            "_id": ObjectId("67c2a0000000000000000302"),
            "order_number": "ORD-2026-1002",
            "customer_name": "Marcus Chen",
            "region": "West",
            "status": "shipped",
            "total": 980.0,
            "items_count": 3,
            "placed_at": datetime(2026, 3, 2, 13, 40, tzinfo=UTC),
            "notes": "Includes 3 notebook seats",
        },
        {
            "_id": ObjectId("67c2a0000000000000000303"),
            "order_number": "ORD-2026-1003",
            "customer_name": "Priya Nair",
            "region": "South",
            "status": "paid",
            "total": 1860.0,
            "items_count": 6,
            "placed_at": datetime(2026, 3, 3, 9, 5, tzinfo=UTC),
            "notes": "Enterprise expansion across regional teams",
        },
        {
            "_id": ObjectId("67c2a0000000000000000304"),
            "order_number": "ORD-2026-1004",
            "customer_name": "Tomasz Kowalski",
            "region": "East",
            "status": "pending",
            "total": 540.0,
            "items_count": 2,
            "placed_at": datetime(2026, 3, 4, 15, 20, tzinfo=UTC),
            "notes": "Awaiting purchase order confirmation",
        },
        {
            "_id": ObjectId("67c2a0000000000000000305"),
            "order_number": "ORD-2026-1005",
            "customer_name": "Elena Vance",
            "region": "North",
            "status": "paid",
            "total": 1150.0,
            "items_count": 3,
            "placed_at": datetime(2026, 3, 5, 11, 50, tzinfo=UTC),
            "notes": "Additional storage and audit retention",
        },
        {
            "_id": ObjectId("67c2a0000000000000000306"),
            "order_number": "ORD-2026-1006",
            "customer_name": "Priya Nair",
            "region": "South",
            "status": "shipped",
            "total": 790.0,
            "items_count": 2,
            "placed_at": datetime(2026, 3, 6, 16, 10, tzinfo=UTC),
            "notes": "Quarterly reporting add-on",
        },
    ]

    return {
        "customers": customers,
        "products": products,
        "orders": orders,
    }


def _uri_with_database(dsn: str, db_name: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit(
        (parts.scheme, parts.netloc, f"/{db_name}", parts.query, "")
    )


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server_ready(
    is_started: Callable[[], bool],
    is_alive: Callable[[], bool],
    *,
    timeout_seconds: float = 20.0,
    poll_interval: float = 0.05,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while not is_started():
        if not is_alive():
            raise ScreenshotCaptureError(
                "Local Beanie Admin server exited before becoming ready",
                hint="Verify MONGODB_DSN is reachable and beanie[admin] dependencies are installed.",
            )
        if time.monotonic() > deadline:
            raise ScreenshotCaptureError(
                "Timed out waiting for local Beanie Admin server to start",
                hint="Check that MongoDB is running and responsive on MONGODB_DSN.",
            )
        time.sleep(poll_interval)


def _seed_sample_notebook(notebook_dir: Path) -> str:
    """Write a deterministic nbformat 4 notebook with a real beanie.charts output."""
    notebook_id = "revenue-analysis"
    notebook_payload: dict[str, Any] = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "beanie": {
                "version": 1,
                "title": "Q1 Revenue Analysis",
                "keep_output": True,
                "saved_at": "2026-03-06T16:15:00+00:00",
            },
            "kernelspec": {
                "name": "python3",
                "display_name": "Python 3",
                "language": "python",
            },
        },
        "cells": [
            {
                "id": "c1",
                "cell_type": "code",
                "execution_count": 1,
                "metadata": {"beanie": {"collections": ["orders"]}},
                "source": [
                    "rows = await (\n",
                    "    Order.find()\n",
                    "    .frame()\n",
                    "    .group_by('region')\n",
                    "    .agg(revenue=agg.Sum(Order.total))\n",
                    "    .sort('-revenue')\n",
                    "    .to_list()\n",
                    ")\n",
                    "chart.bar(\n",
                    "    rows,\n",
                    "    x='region',\n",
                    "    y='revenue',\n",
                    "    title='Revenue by region',\n",
                    "    subtitle='Q1 seeded orders (USD)',\n",
                    ")",
                ],
                "outputs": [
                    {
                        "output_type": "display_data",
                        "metadata": {},
                        "data": {
                            "application/vnd.beanie.chart+json": {
                                "kind": "bar",
                                "columns": {
                                    "region": [
                                        "South",
                                        "North",
                                        "West",
                                        "East",
                                    ],
                                    "revenue": [2650, 2570, 980, 540],
                                },
                                "x": "region",
                                "y": "revenue",
                                "options": {
                                    "title": "Revenue by region",
                                    "subtitle": "Q1 seeded orders (USD)",
                                },
                            }
                        },
                    }
                ],
            }
        ],
    }
    (notebook_dir / f"{notebook_id}.ipynb").write_text(
        json.dumps(notebook_payload, indent=2) + "\n",
        encoding="utf-8",
    )
    return notebook_id


@contextmanager
def _running_admin_server(
    dsn: str,
) -> Iterator[tuple[str, str, str]]:
    """Start a temporary seeded local Beanie Admin server and clean it up."""
    db_name = f"{TEMP_DB_PREFIX}{uuid.uuid4().hex[:12]}"
    seed = build_seed_documents()
    client: MongoClient[dict[str, Any]] = MongoClient(dsn)
    temp_dir = tempfile.TemporaryDirectory(prefix="beanie-doc-shots-nb-")

    try:
        database = client[db_name]
        for coll_name, docs in seed.items():
            database[coll_name].insert_many(docs)

        key = secrets.token_urlsafe(24)
        app_uri = _uri_with_database(dsn, db_name)
        _seed_sample_notebook(Path(temp_dir.name))
        config = AdminConfig(
            key=key,
            notebook=NotebookMode.LOCAL,
            notebook_folder=temp_dir.name,
            store_sensitive_outputs=True,
        )
        panel = create_admin_app(
            config,
            uri=app_uri,
            models=[Order, Product, Customer],
        )

        @asynccontextmanager
        async def _lifespan(_site: FastAPI) -> AsyncIterator[None]:
            async_client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(
                dsn
            )
            try:
                await init_beanie(
                    database=async_client[db_name],
                    document_models=[Order, Product, Customer],
                )
                async with admin_lifespan(panel):
                    yield
            finally:
                await async_client.close()

        app = FastAPI(lifespan=_lifespan)
        app.mount("/", panel)
        port = _free_loopback_port()
        uv_config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(uv_config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            _wait_for_server_ready(lambda: server.started, thread.is_alive)
            yield (
                f"http://127.0.0.1:{port}",
                key,
                str(seed["orders"][0]["_id"]),
            )
        finally:
            server.should_exit = True
            thread.join(timeout=10.0)
    finally:
        client.drop_database(db_name)
        client.close()
        temp_dir.cleanup()


def _wait_settled(page: Page) -> None:
    page.wait_for_load_state("networkidle")
    page.evaluate(
        "() => document.fonts ? document.fonts.ready : Promise.resolve()"
    )
    page.wait_for_timeout(150)


def _apply_theme(page: Page, theme: Theme) -> None:
    page.evaluate(
        """(t) => {
            localStorage.setItem('beanie-admin-theme', t);
            document.documentElement.setAttribute('data-theme', t);
        }""",
        theme.value,
    )
    page.wait_for_timeout(100)


def _authenticate_context(
    context: BrowserContext,
    base_url: str,
    key: str,
    theme: Theme,
) -> Page:
    page = context.new_page()
    page.goto(f"{base_url}/?key={key}", wait_until="networkidle")
    _apply_theme(page, theme)
    page.reload(wait_until="networkidle")
    _apply_theme(page, theme)
    _wait_settled(page)
    return page


@dataclass(frozen=True)
class _CaptureSession:
    page: Page
    base_url: str
    first_order_id: str


def _capture_admin_overview(session: _CaptureSession, theme: Theme) -> bytes:
    session.page.goto(f"{session.base_url}/", wait_until="networkidle")
    _apply_theme(session.page, theme)
    _wait_settled(session.page)
    return session.page.screenshot(type="png")


def _capture_admin_inline_edit(
    session: _CaptureSession, theme: Theme
) -> bytes:
    page = session.page
    page.goto(f"{session.base_url}/c/orders", wait_until="networkidle")
    _apply_theme(page, theme)
    _wait_settled(page)

    pencil = page.locator("[data-field='notes'] [data-inline-pencil]").first
    pencil.click()
    editor = page.locator(
        "[data-field='notes'] input, [data-field='notes'] textarea"
    ).first
    editor.wait_for(state="visible", timeout=5000)
    editor.fill("Priority renewal approved for Q1 analytics cluster")
    editor.press("Enter")
    page.locator("#inline-bar:not([hidden])").wait_for(
        state="visible", timeout=5000
    )
    _wait_settled(page)
    return page.screenshot(type="png")


def _capture_admin_document_drawer(
    session: _CaptureSession,
    theme: Theme,
) -> bytes:
    page = session.page
    page.goto(
        f"{session.base_url}/c/orders/d/{session.first_order_id}",
        wait_until="networkidle",
    )
    _apply_theme(page, theme)
    _wait_settled(page)

    duplicate_link = page.locator("a:has-text('Duplicate')").first
    duplicate_link.click()
    page.locator("#admin-dialog-body form").wait_for(
        state="visible", timeout=5000
    )
    _wait_settled(page)
    return page.screenshot(type="png")


def _capture_charts_analytics(session: _CaptureSession, theme: Theme) -> bytes:
    page = session.page
    analysis_url = (
        f"{session.base_url}/c/orders/analysis"
        "?s=group|region|revenue=sum:total,orders=count"
        "&s=sort|revenue|desc"
        "&show=bar"
    )
    page.goto(analysis_url, wait_until="networkidle")
    _apply_theme(page, theme)
    page.locator(".chart-card svg").first.wait_for(
        state="visible", timeout=5000
    )
    _wait_settled(page)
    return page.screenshot(type="png")


def _capture_admin_notebook(session: _CaptureSession, theme: Theme) -> bytes:
    page = session.page
    page.goto(
        f"{session.base_url}/notebook/revenue-analysis",
        wait_until="networkidle",
    )
    _apply_theme(page, theme)
    page.locator(".nb-cell svg").first.wait_for(state="visible", timeout=10000)
    _wait_settled(page)
    return page.screenshot(type="png")


_CAPTURE_HANDLERS: dict[str, Callable[[_CaptureSession, Theme], bytes]] = {
    "admin-overview": _capture_admin_overview,
    "admin-inline-edit": _capture_admin_inline_edit,
    "admin-document-drawer": _capture_admin_document_drawer,
    "charts-analytics": _capture_charts_analytics,
    "admin-notebook": _capture_admin_notebook,
}


def capture_screenshots(
    dsn: str,
    config: CaptureConfig | None = None,
    *,
    slugs: Sequence[str] | None = None,
) -> tuple[Path, ...]:
    """Capture and validate light/dark Playwright screenshots for selected slugs."""
    effective_config = CaptureConfig() if config is None else config
    selected = _resolve_specs(slugs)
    effective_config.output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as exc:
        raise ScreenshotCaptureError(
            "playwright is required to capture documentation screenshots",
            hint="Install playwright (`pip install playwright && playwright install chromium`) before running capture_doc_screenshots.py.",
        ) from exc

    with (
        _running_admin_server(dsn) as (
            base_url,
            key,
            first_order_id,
        ),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch(headless=True)
        try:
            for theme in effective_config.themes:
                context = browser.new_context(
                    viewport={
                        "width": effective_config.viewport_width,
                        "height": effective_config.viewport_height,
                    },
                    device_scale_factor=effective_config.device_scale_factor,
                    color_scheme=theme.value,
                    reduced_motion="reduce",
                )
                try:
                    page = _authenticate_context(context, base_url, key, theme)
                    session = _CaptureSession(
                        page=page,
                        base_url=base_url,
                        first_order_id=first_order_id,
                    )
                    for spec in selected:
                        handler = _CAPTURE_HANDLERS[spec.slug]
                        png_bytes = handler(session, theme)
                        validate_png_bytes(
                            png_bytes,
                            min_width=effective_config.viewport_width
                            * effective_config.device_scale_factor,
                            min_height=effective_config.viewport_height
                            * effective_config.device_scale_factor,
                        )
                        out_path = (
                            effective_config.output_dir
                            / f"{spec.slug}-{theme.value}.png"
                        )
                        out_path.write_bytes(png_bytes)
                        written.append(out_path)
                finally:
                    context.close()
        finally:
            browser.close()

    return tuple(written)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for capturing documentation screenshots."""
    parser = argparse.ArgumentParser(
        description=(
            "Capture deterministic light and dark Playwright screenshots "
            "for Beanie documentation."
        )
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List all configured screenshot slugs and exit.",
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="MongoDB connection string (defaults to MONGODB_DSN env var).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory where PNG screenshots are written.",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=None,
        help="Capture only the named screenshot slug (repeatable).",
    )
    args = parser.parse_args(argv)

    if args.list:
        for spec in SCREENSHOT_SPECS:
            print(f"{spec.slug}\t{spec.doc_rel_path}\t{spec.description}")
        return 0

    try:
        _resolve_specs(args.only)
        dsn = resolve_dsn(args.dsn)
        config = CaptureConfig(output_dir=args.output_dir)
        written = capture_screenshots(dsn, config, slugs=args.only)
    except ScreenshotCaptureError as exc:
        print(f"Error: {exc}\nHint: {exc.hint}", file=sys.stderr)
        return 2

    for path in written:
        print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
