"""
Database-level inspection page: dbStats, serverStatus/buildInfo summary,
per-collection storage and document stats, and cross-collection index overview.

Per-collection stats and cross-collection indexes are strictly scoped to the
collections the current principal has Right.READ on and is allowed to view
under policy and ModelCatalog visibility.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from pymongo.errors import OperationFailure, PyMongoError

from beanie._cells import describe
from beanie._rights import Right
from beanie.exceptions import AccessError
from beanie.platform.access import describe_error
from beanie.platform.access._service import DataService
from beanie.platform.admin._common import (
    UNREACHABLE,
    Render,
    collection_rows,
    link,
)
from beanie.platform.admin._schema_pages import index_keys

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

SERVER_STATUS_UNAVAILABLE = (
    "Unavailable (requires clusterMonitor / serverStatus privilege)"
)
_NAMESPACE_NOT_FOUND = 26
_COMMAND_NOT_SUPPORTED_ON_VIEW = 166
_SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")


def format_bytes(size: int | float | None) -> str:
    """Format a byte count in human-readable ASCII units (B, KB, MB, GB, TB)."""
    if size is None:
        return "-"
    value = float(size)
    if value < 0:
        return "-"
    unit_index = 0
    while value >= 1024.0 and unit_index < len(_SIZE_UNITS) - 1:
        value /= 1024.0
        unit_index += 1
    if unit_index == 0:
        return f"{round(value)} B"
    if value >= 100:
        return f"{value:.0f} {_SIZE_UNITS[unit_index]}"
    if value >= 10:
        return f"{value:.1f} {_SIZE_UNITS[unit_index]}"
    return f"{value:.2f} {_SIZE_UNITS[unit_index]}"


def format_uptime(seconds: int | float | None) -> str:
    """Format server uptime in seconds into a compact ASCII duration."""
    if seconds is None:
        return "-"
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if not parts or (days == 0 and hours == 0):
        parts.append(f"{secs}s")
    return " ".join(parts)


@dataclass(frozen=True, slots=True)
class DbStatsSummary:
    database: str
    collections: int
    objects: int
    data_size: str
    storage_size: str
    index_size: str
    avg_obj_size: str


@dataclass(frozen=True, slots=True)
class ServerSummary:
    version: str
    uptime: str | None
    connections_current: int | None
    connections_available: int | None
    memory_resident_mb: int | None
    memory_virtual_mb: int | None
    status_note: str | None


@dataclass(frozen=True, slots=True)
class CollectionStatRow:
    name: str
    label: str
    href: str
    count: int | None
    data_size: str
    storage_size: str
    index_size: str
    avg_obj_size: str
    index_count: int | None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class CrossIndexRow:
    collection: str
    collection_label: str
    collection_href: str
    name: str
    keys: str
    flags: tuple[str, ...]
    size: str | None
    ops: int | None
    since: str | None
    unused: bool


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return int(value)
    return None


def build_db_stats(database: str, raw: Mapping[str, Any]) -> DbStatsSummary:
    """Convert raw MongoDB `dbStats` output into a typed summary."""
    return DbStatsSummary(
        database=database,
        collections=_as_int(raw.get("collections")) or 0,
        objects=_as_int(raw.get("objects")) or 0,
        data_size=format_bytes(raw.get("dataSize")),
        storage_size=format_bytes(raw.get("storageSize")),
        index_size=format_bytes(raw.get("indexSize")),
        avg_obj_size=format_bytes(raw.get("avgObjSize")),
    )


def build_server_summary(
    status: Mapping[str, Any] | None,
    build_info: Mapping[str, Any] | None = None,
) -> ServerSummary:
    """Convert `serverStatus` (or fallback `buildInfo`) into a typed summary."""
    if status is None:
        version = str(build_info.get("version", "")) if build_info else ""
        return ServerSummary(
            version=version,
            uptime=None,
            connections_current=None,
            connections_available=None,
            memory_resident_mb=None,
            memory_virtual_mb=None,
            status_note=SERVER_STATUS_UNAVAILABLE,
        )
    connections = status.get("connections")
    conn_map: Mapping[str, Any] = (
        connections if isinstance(connections, Mapping) else {}
    )
    mem = status.get("mem")
    mem_map: Mapping[str, Any] = mem if isinstance(mem, Mapping) else {}
    version = str(
        status.get("version")
        or (build_info.get("version", "") if build_info else "")
    )
    return ServerSummary(
        version=version,
        uptime=format_uptime(status.get("uptime")),
        connections_current=_as_int(conn_map.get("current")),
        connections_available=_as_int(conn_map.get("available")),
        memory_resident_mb=_as_int(mem_map.get("resident")),
        memory_virtual_mb=_as_int(mem_map.get("virtual")),
        status_note=None,
    )


class DatabasePages:
    """Handler for the database-level inspection page."""

    def __init__(self, state: AdminState, render: Render) -> None:
        self.state = state
        self.render = render

    async def _fetch_db_stats(
        self, service: DataService
    ) -> tuple[DbStatsSummary | None, str | None]:
        try:
            raw = await service.database.command(
                "dbStats", maxTimeMS=service.policy.max_time_ms
            )
        except PyMongoError as error:
            return None, describe_error(error)
        return build_db_stats(service.database.name, raw), None

    async def _fetch_server_summary(
        self, service: DataService
    ) -> ServerSummary:
        status: Mapping[str, Any] | None = None
        build_info: Mapping[str, Any] | None = None
        try:
            status = await service.database.command(
                "serverStatus", maxTimeMS=service.policy.max_time_ms
            )
        except PyMongoError:
            status = None
        if status is None or not status.get("version"):
            try:
                build_info = await service.database.command(
                    "buildInfo", maxTimeMS=service.policy.max_time_ms
                )
            except PyMongoError:
                build_info = None
        return build_server_summary(status, build_info)

    async def _collection_stats(
        self,
        service: DataService,
        request: Request,
        row: Mapping[str, Any],
    ) -> tuple[CollectionStatRow, dict[str, int]]:
        name = str(row["name"])
        label = str(row["label"])
        href = link(request, f"/c/{quote(name, safe='')}")
        try:
            cursor = await service.database[name].aggregate(
                [{"$collStats": {"storageStats": {}}}],
                maxTimeMS=service.policy.max_time_ms,
            )
            docs = await cursor.to_list(length=1)
        except OperationFailure as error:
            if error.code == _NAMESPACE_NOT_FOUND:
                return (
                    CollectionStatRow(
                        name=name,
                        label=label,
                        href=href,
                        count=0,
                        data_size="0 B",
                        storage_size="0 B",
                        index_size="0 B",
                        avg_obj_size="0 B",
                        index_count=0,
                        note="not created yet",
                    ),
                    {},
                )
            if error.code == _COMMAND_NOT_SUPPORTED_ON_VIEW:
                try:
                    count = await service.estimated_count(name)
                except (AccessError, PyMongoError):
                    count = None
                return (
                    CollectionStatRow(
                        name=name,
                        label=label,
                        href=href,
                        count=count,
                        data_size="-",
                        storage_size="-",
                        index_size="-",
                        avg_obj_size="-",
                        index_count=None,
                        note="view",
                    ),
                    {},
                )
            return (
                CollectionStatRow(
                    name=name,
                    label=label,
                    href=href,
                    count=None,
                    data_size="-",
                    storage_size="-",
                    index_size="-",
                    avg_obj_size="-",
                    index_count=None,
                    note="stats unavailable",
                ),
                {},
            )
        except PyMongoError:
            return (
                CollectionStatRow(
                    name=name,
                    label=label,
                    href=href,
                    count=None,
                    data_size="-",
                    storage_size="-",
                    index_size="-",
                    avg_obj_size="-",
                    index_count=None,
                    note="stats unavailable",
                ),
                {},
            )

        if not docs:
            return (
                CollectionStatRow(
                    name=name,
                    label=label,
                    href=href,
                    count=0,
                    data_size="0 B",
                    storage_size="0 B",
                    index_size="0 B",
                    avg_obj_size="0 B",
                    index_count=0,
                    note="not created yet",
                ),
                {},
            )

        storage = docs[0].get("storageStats")
        storage_map: Mapping[str, Any] = (
            storage if isinstance(storage, Mapping) else {}
        )
        raw_index_sizes = storage_map.get("indexSizes")
        index_sizes: dict[str, int] = (
            {
                str(idx_name): int(idx_size)
                for idx_name, idx_size in raw_index_sizes.items()
                if isinstance(idx_size, int | float)
                and not isinstance(idx_size, bool)
            }
            if isinstance(raw_index_sizes, Mapping)
            else {}
        )
        return (
            CollectionStatRow(
                name=name,
                label=label,
                href=href,
                count=_as_int(storage_map.get("count")),
                data_size=format_bytes(storage_map.get("size")),
                storage_size=format_bytes(storage_map.get("storageSize")),
                index_size=format_bytes(storage_map.get("totalIndexSize")),
                avg_obj_size=format_bytes(storage_map.get("avgObjSize")),
                index_count=_as_int(storage_map.get("nindexes")),
            ),
            index_sizes,
        )

    async def _collection_indexes(
        self,
        service: DataService,
        request: Request,
        row: Mapping[str, Any],
        index_sizes: Mapping[str, int],
    ) -> list[CrossIndexRow]:
        name = str(row["name"])
        label = str(row["label"])
        href = link(request, f"/c/{quote(name, safe='')}/indexes")
        try:
            schema = await service.schema(name)
        except (AccessError, PyMongoError):
            return []
        usage: dict[str, tuple[int, Any]] = {}
        try:
            usage = await service.index_usage(name)
        except (AccessError, PyMongoError):
            usage = {}

        rows: list[CrossIndexRow] = []
        for spec in schema.indexes:
            ops, since = usage.get(spec.name, (None, None))
            unused = ops == 0 and spec.name != "_id_"
            flags = tuple(
                flag
                for flag, on in (
                    ("unique", spec.unique),
                    ("sparse", spec.sparse),
                    (
                        f"TTL {spec.expire_after_seconds}s",
                        spec.expire_after_seconds is not None,
                    ),
                    ("partial", spec.partial_filter is not None),
                )
                if on
            )
            raw_size = index_sizes.get(spec.name)
            rows.append(
                CrossIndexRow(
                    collection=name,
                    collection_label=label,
                    collection_href=href,
                    name=spec.name,
                    keys=index_keys(spec.keys),
                    flags=flags,
                    size=format_bytes(raw_size)
                    if raw_size is not None
                    else None,
                    ops=ops,
                    since=describe(since).text if since is not None else None,
                    unused=unused,
                )
            )
        return rows

    async def database_page(self, request: Request) -> HTMLResponse:
        service = await self.state.ensure(request)
        if service is None:
            return await self.render(
                request,
                "error.html",
                status=503,
                heading=UNREACHABLE,
                message=self.state.error or UNREACHABLE,
            )

        db_stats, db_stats_note = await self._fetch_db_stats(service)
        server = await self._fetch_server_summary(service)

        try:
            all_collections = await service.collections()
        except (AccessError, PyMongoError):
            all_collections = []

        # Scope strictly to collections the current principal may read and view.
        readable = [
            info for info in all_collections if Right.READ in info.rights
        ]
        visible_rows = collection_rows(self.state, readable)

        collection_stats: list[CollectionStatRow] = []
        cross_indexes: list[CrossIndexRow] = []
        for row in visible_rows:
            stat_row, index_sizes = await self._collection_stats(
                service, request, row
            )
            collection_stats.append(stat_row)
            if stat_row.note != "view":
                cross_indexes.extend(
                    await self._collection_indexes(
                        service, request, row, index_sizes
                    )
                )

        return await self.render(
            request,
            "database.html",
            tab="database",
            database=service.database.name,
            db_stats=db_stats,
            db_stats_note=db_stats_note,
            server=server,
            collection_stats=collection_stats,
            cross_indexes=cross_indexes,
        )


def add_database_routes(
    app: FastAPI, state: AdminState, render: Render
) -> None:
    pages = DatabasePages(state, render)
    app.get("/database", response_class=HTMLResponse)(pages.database_page)
