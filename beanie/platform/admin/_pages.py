"""
The pages that browse a database: a collection as a table, one document, and
the small JSON API the pages stand on.

Every read goes through the data service, so the limits and the privileges
of the database user are the same here as anywhere else.
A refused or failed request becomes a notice on the page, never a crash.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import quote

from bson import ObjectId
from bson.dbref import DBRef
from bson.errors import InvalidId
from fastapi import FastAPI, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from pymongo.errors import PyMongoError

from beanie._cells import Cell, describe
from beanie._codec.ejson import to_ejson
from beanie._codec.ids import id_text
from beanie._odm.queries.scope import DELETED_KEY, row_is_marked
from beanie._rights import Right
from beanie._time import utcnow
from beanie.exceptions import (
    AccessError,
    FilterError,
    JournalError,
    PathError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._service import DataService
from beanie.platform.admin._action_pages import action_label, action_name
from beanie.platform.admin._browse import (
    LABEL_FIELDS,
    MAX_DRILL_COLUMNS,
    OPS,
    IdTypes,
    Node,
    check_filter_conditions,
    combine,
    crumbs,
    date_field_paths,
    default_columns,
    dig,
    encode_path_segment,
    field_ops_map,
    field_paths,
    find_field,
    get_path,
    join_path,
    json_literal,
    label_of,
    link_value,
    order_spec,
    outline,
    parse_condition,
    parse_query,
    pill_tone,
    reference_target,
    search_filter,
    sort_keys,
    sort_text,
    summary_of,
    summary_parts,
    tree,
    validate_inside_path,
)
from beanie.platform.admin._common import (
    OPENED,
    Render,
    check_right,
    collection_rights,
    decode_doc_id,
    doc_path,
    encode_doc_id,
    fetch_document,
    link,
    matches_declared_id_type,
    opener,
    person_name,
    tab_links,
    too_large_note,
    whole_for_editing,
)
from beanie.platform.admin._document_cards import reference_id, side_cards
from beanie.platform.admin._editing import (
    arranged,
    document_json,
    enum_options,
    inline_fields,
)
from beanie.platform.admin._models import ModelView, id_types
from beanie.platform.admin._selection import picked_filter
from beanie.platform.admin._stored_files import (
    declares_file,
    file_at,
    send_file,
    stored_file,
)
from beanie.platform.admin._table_cells import (
    TableCells,
    load_reference_labels,
)
from beanie.platform.explore._cost import parse_explain

if TYPE_CHECKING:
    from beanie.platform.access._journal import JournalEntry
    from beanie.platform.admin._app import AdminState

DEFAULT_SIZE = 20
# a field the model declares and the document does not have: one row of the
# page, empty, so that it can be filled in
NOT_SET: dict[str, Any] = {
    "depth": 0,
    "cell": Cell("not set", "neutral", "not set"),
    "parts": None,
    "count": None,
    "inside": None,
    "download": None,
    "name": "",
    "target": None,
    "href": None,
}
FLASH = {
    "saved_object": "Saved by object: the hooks of the model were skipped (run_hooks is off). The change is in the edit log.",
    "saved_hooks": "Saved by object: the hooks of the model ran. The change is in the edit log.",
    "deleted": "Deleted by query: no hook of the model ran and the model did not validate. The deletion is in the edit log.",
    "deleted_object": "Deleted by object: the hooks of the model were skipped (run_hooks is off). The deletion is in the edit log.",
    "deleted_hooks": "Deleted by object: the hooks of the model ran. The deletion is in the edit log.",
    "restored": "Restored by query: no hook of the model ran and the model did not validate. The restore is in the edit log.",
    "restored_object": "Restored by object: the hooks of the model were skipped (run_hooks is off). The restore is in the edit log.",
    "restored_hooks": "Restored by object: the hooks of the model ran. The restore is in the edit log.",
    "added_object": "Added by object: the hooks of the model were skipped (run_hooks is off). The new document is in the edit log.",
    "added_hooks": "Added by object: the hooks of the model ran. The new document is in the edit log.",
}
MAX_SIZE = 100
QUICK_VALUES = 8
FIELD_CHOICES = 300
MAX_CHOSEN_COLUMNS = 20
VIEWS = ("list", "json", "table")
DRILL_ROWS = 200
EXPORT_FORMATS = ("json", "csv")


async def quick_filters(
    service: DataService,
    collection: str,
    view: Any,
    keep: list[tuple[str, str]],
    path: str,
    request: Request,
) -> list[dict[str, Any]]:
    """Common values of the `list_filter` fields, each a link that filters."""
    out: list[dict[str, Any]] = []
    if view.class_key:
        # a root with children: one button per class
        out.append(
            {
                "field": "class",
                "values": [
                    {
                        "text": class_id,
                        "href": link(
                            request,
                            path,
                            [
                                p
                                for p in keep
                                if p[0] != "page" and p[0] != "raw"
                            ]
                            + [("f", f"{view.class_key}|is|{class_id}")],
                        ),
                    }
                    for class_id in sorted(view.classes)
                ],
            }
        )
    for name in view.list_filter:
        try:
            found = await service.aggregate(
                collection,
                [
                    {"$match": {name: {"$ne": None}}},
                    {"$sortByCount": f"${name}"},
                    {"$limit": QUICK_VALUES * 2},
                ],
                limit=QUICK_VALUES * 2,
            )
        except (AccessError, PyMongoError):
            continue
        values = [
            row["_id"]
            for row in found.documents
            if isinstance(row.get("_id"), str | int | float | bool)
            and len(str(row["_id"])) <= 40
        ][:QUICK_VALUES]
        if not values:
            continue
        out.append(
            {
                "field": name,
                "values": [
                    {
                        "text": json_text(v),
                        "href": link(
                            request,
                            path,
                            [
                                p
                                for p in keep
                                if p[0] != "page" and p[0] != "raw"
                            ]
                            + [("f", f"{name}|is|{json_text(v)}")],
                        ),
                    }
                    for v in values
                ],
            }
        )
    return out


def reference_links(
    request: Request, root: Any, known: Collection[str]
) -> Callable[[str, Any], str | None]:
    """The address of the document a value points to, for a value that does."""

    def href(path: str, value: Any) -> str | None:
        target: str | None
        if isinstance(value, DBRef):
            target, doc_id = value.collection, value.id
        elif isinstance(value, ObjectId) and path not in ("", "_id"):
            target = reference_target(root, path, known)
            doc_id = value
        else:
            return None
        if target is None:
            return None
        return link(
            request,
            doc_path(target, doc_id),
        )

    return href


def json_text(value: Any) -> str:
    """A value as it is typed in a condition: true, 3, text."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


SEARCH_LENGTH = 200


def search_text(text: str) -> str:
    """The text of the search box as the list, the export and the plan read
    it: without the spaces around it, at most `SEARCH_LENGTH` letters."""
    return text.strip()[:SEARCH_LENGTH]


def shows_deleted(service: DataService, collection: str, asked: bool) -> bool:
    """True when the list shows deleted documents: they were asked for and the
    collection has soft delete."""
    return asked and collection in service.soft_delete


def listing(
    view: Any,
    root: Any,
    f: list[str],
    raw: str | None,
    q: str,
    sort: str | None,
    ids: IdTypes,
) -> tuple[dict[str, Any], list[Any], Any, str | None]:
    """The filter and the order of a list: the chips, the search (`q` is the
    text of `search_text`) and the model. `ids` are the `_id` types of the
    models, which a link filter reads its text by."""
    flt, conditions, order, bad_query = parse_query(root, f, raw, sort, ids)
    if view is not None:
        flt = combine(search_filter(view.search_fields, q), flt)
        if order is None and not sort:
            order = order_spec(view.ordering)
    return flt, conditions, order, bad_query


def default_list_columns(view: Any, root: Any) -> list[str]:
    """The columns of a list nobody chose columns for: the ones of the model
    (`list_display`), else the fields."""
    if view is not None and view.list_display:
        return list(view.list_display)
    return default_columns(root) if root is not None else ["_id"]


def table_text(value: Any) -> str:
    """A value as one text for a CSV file."""
    if isinstance(value, Mapping | list | tuple):
        return json.dumps(to_ejson(value, typed=True), ensure_ascii=False)
    cell = describe(value)
    return cell.full or cell.text


FORMULA_STARTS = ("=", "+", "-", "@")


def csv_cell(value: Any) -> str:
    """
    A value as one cell of a CSV file. A text that starts like a formula
    (`=`, `+`, `-`, `@`) gets a `'` in front, so a spreadsheet shows it as
    text and never runs it; a number or any other value is written as it is.
    """
    text = table_text(value)
    if isinstance(value, str) and text.startswith(FORMULA_STARTS):
        return "'" + text
    return text


def _attachment(name: str) -> str:
    """The header of a downloaded file. A name with other letters than ASCII
    goes in the `filename*` form (RFC 6266) with an ASCII `filename` beside
    it; an HTTP header is Latin-1 and `"` or a line break must not get in."""
    plain = "".join(
        c if c.isascii() and c.isprintable() and c not in '"\\' else "_"
        for c in name
    )
    if plain == name:
        return f'attachment; filename="{name}"'
    return (
        f'attachment; filename="{plain}"; '
        f"filename*=UTF-8''{quote(name, safe='')}"
    )


@dataclass
class ListRequest:
    """What the list page was asked for: the query string, as it came."""

    page: int
    size: int | None
    sort: str | None
    f: list[str]
    raw: str | None
    q: str
    cols: list[str]
    mode: str
    deleted: bool = False


_IN_PROGRESS_SECONDS = 120
DAMAGED_ROW = "damaged row"


def status_word(entry: JournalEntry) -> str:
    """
    What the history says about an entry. An entry that was written and never
    closed is not "failed": the change may have been made (the process ended
    between the two writes, or closing it failed). Young ones are still
    running.
    """
    status = entry.status
    if status == "pending":
        at = entry.at
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        age = (utcnow() - at).total_seconds()
        if age < _IN_PROGRESS_SECONDS:
            return "in progress"
        return "unknown"
    if status == "failed_partial_unknown":
        return "failed, some rows may have changed"
    if status == "interrupted":
        return "interrupted, the change may have been made"
    return str(status)


def status_kind(status: str) -> str:
    if status == "done":
        return "ok"
    if status in ("failed", "failed_partial_unknown"):
        return "bad"
    return "other"


class TableListing:
    """
    One run of the list page. It is made from the request, then goes through
    the steps in order: `redirect`, `prepare`, `read`, `context`.
    """

    def __init__(
        self,
        pages: BrowsePages,
        request: Request,
        service: DataService,
        collection: str,
        ask: ListRequest,
    ) -> None:
        self.pages = pages
        self.request = request
        self.service = service
        self.collection = collection
        self.ask = ask
        self.path = f"/c/{quote(collection, safe='')}"
        self.problems: list[str] = []
        self.view = pages.state.models.view(collection)
        self.default_size = (
            self.view.page_size if self.view is not None else DEFAULT_SIZE
        )
        self.size = self.default_size if ask.size is None else ask.size
        self.q = search_text(ask.q) if self.view is not None else ""
        self.soft = collection in service.soft_delete
        self.deleted_key = service.soft_delete.get(collection, DELETED_KEY)
        self.can_edit = False
        self.options: dict[str, list[str]] = {}
        # the documents of the page that an editor reads whole (see
        # `whole_for_editing`), by the key of their id
        self.whole: dict[Any, Any] = {}
        self.show_deleted = shows_deleted(service, collection, ask.deleted)
        self.keep = self.kept()
        self.root: Any = None
        self.chosen: list[str] = []
        self.columns: list[str] = []
        self.linked: list[str] = []
        self.names: set[str] = set()
        self.flt: dict[str, Any] = {}
        self.conditions: list[Any] = []
        self.order: Any = None
        self.bad_query: str | None = None
        self.page = 1
        self.cells = TableCells(request, self.path, {}, set(), None)
        self.rows: list[dict[str, Any]] = []
        self.cards: list[dict[str, Any]] = []
        self.truncated = False
        self.notes: list[str] = []
        self.too_large = ""
        self.matching: int | None = None
        self.exact = False
        self.estimated: Any = None

    def kept(self) -> list[tuple[str, str]]:
        """The parts of the address that every link of the page keeps."""
        ask = self.ask
        keep = [("f", text) for text in ask.f]
        if ask.mode != "list":
            keep.append(("view", ask.mode))
        if ask.raw:
            keep.append(("raw", ask.raw))
        if self.q:
            keep.append(("q", self.q))
        if ask.sort:
            keep.append(("sort", ask.sort))
        if self.size != self.default_size:
            keep.append(("size", str(self.size)))
        if self.show_deleted:
            keep.append(("deleted", "1"))
        keep.extend(("cols", c) for c in ask.cols[:MAX_CHOSEN_COLUMNS])
        return keep

    def go(self, keep: list[tuple[str, str]]) -> RedirectResponse:
        return RedirectResponse(
            link(self.request, self.path, keep), status_code=303
        )

    def redirect(
        self,
        field: str | None,
        op: str | None,
        value: str,
        sort_field: str | None,
        sort_dir: str,
    ) -> RedirectResponse | None:
        """A condition or a sort key from the form goes into the address."""
        if field and op:
            try:
                added = parse_condition(f"{field}|{op}|{value}")
            except FilterError as error:
                self.problems.append(describe_error(error))
            else:
                keep = [p for p in self.keep if p[0] != "raw"]
                return self.go([*keep, ("f", added.text())])
        if sort_field and sort_field.strip():
            name = sort_field.strip()
            keys = [k for k in sort_keys(self.ask.sort) if k[0] != name]
            keys.append((name, -1 if sort_dir == "desc" else 1))
            keep = [p for p in self.keep if p[0] != "sort"]
            return self.go([*keep, ("sort", sort_text(keys))])
        return None

    def chosen_columns(self) -> list[str]:
        """The columns the person picked that exist and may be shown."""
        chosen: list[str] = []
        for name in self.ask.cols[:MAX_CHOSEN_COLUMNS]:
            if name == "_id" or self.shown(name):
                chosen.append(name)
            else:
                self.problems.append(
                    f"There is no such field to show: {name[:80]}"
                )
        return chosen

    def shown(self, name: str) -> bool:
        if self.root is None or find_field(self.root, name) is None:
            return False
        return True

    def pick_columns(self) -> list[str]:
        """The chosen columns, else the ones of the model, else the fields."""
        return self.chosen or default_list_columns(self.view, self.root)

    def enum_columns(self) -> set[str]:
        """The columns drawn as pills: a few named values, one class key."""
        enums = {
            c
            for c in self.columns
            if self.root is not None and self.is_pill_column(c)
        }
        if self.view is not None and self.view.class_key:
            enums.add(self.view.class_key)
        return enums

    def is_pill_column(self, column: str) -> bool:
        schema_field = find_field(self.root, column)
        if schema_field is None or not schema_field.hints.enum_values:
            return False
        return any(
            pill_tone(v) != "neutral" for v in schema_field.hints.enum_values
        )

    async def prepare(self) -> None:
        """The filter, the order, the columns and how cells are drawn."""
        ask, service, view = self.ask, self.service, self.view
        self.root = await self.pages.schema_root(service, self.collection)
        self.chosen = self.chosen_columns()
        self.keep = [
            *(p for p in self.keep if p[0] != "cols"),
            *(("cols", c) for c in self.chosen),
        ]
        self.flt, self.conditions, self.order, self.bad_query = listing(
            view,
            self.root,
            ask.f,
            ask.raw,
            self.q,
            ask.sort,
            id_types(self.pages.state.models.views),
        )
        if self.bad_query:
            self.problems.append(self.bad_query)
        self.size = max(1, min(self.size, MAX_SIZE, service.policy.max_limit))
        self.page = max(1, ask.page)
        self.columns = self.pick_columns()
        self.linked = (
            [c for c in view.list_display_links if c in self.columns]
            if view is not None
            else []
        ) or self.columns[:1]
        self.names = set(await service.collection_names())
        self.id_types = service.id_type(self.collection)
        held = await collection_rights(service, self.collection)
        self.can_edit = Right.EDIT in held
        self.options = enum_options(service.declared(self.collection).root)
        targets = {
            c: reference_target(self.root, c, self.names)
            for c in self.columns
            if c != "_id" and self.root is not None
        }
        self.cells = TableCells(
            self.request,
            self.path,
            targets,
            self.enum_columns(),
            view.class_key if view is not None else None,
        )

    def row_links(self, doc_id: Any) -> dict[str, str]:
        """Duplicate and delete of one document."""
        one = f"{self.path}/d/{encode_doc_id(doc_id)}"
        return {
            "duplicate": link(
                self.request, f"{self.path}/new", [("copy", id_text(doc_id))]
            ),
            "delete": link(self.request, f"{one}/delete", []),
        }

    def add(self, document: Mapping[str, Any]) -> None:
        """One document, as a row of the table or a card of the list."""
        doc_id = document.get("_id")
        reachable = matches_declared_id_type(doc_id, self.id_types)
        gone = self.soft and row_is_marked(document, self.deleted_key)
        href = (
            link(
                self.request,
                f"{self.path}/d/{encode_doc_id(doc_id)}",
                [("deleted", "1")] if gone else [],
            )
            if reachable
            else None
        )
        source = self.whole.get(TableCells.key(doc_id), document)
        if reachable and source is None and self.too_large not in self.notes:
            self.notes.append(self.too_large)
        edit = (
            inline_fields(
                source,
                self.view,
                id_types(self.pages.state.models.views),
                self.options,
                lookup_url=lambda target: link(
                    self.request, f"/c/{quote(target, safe='')}/lookup"
                ),
            )
            if reachable and self.can_edit and not gone and source is not None
            else {}
        )
        entry = {
            **(
                self.row_links(doc_id)
                if reachable
                else {"duplicate": "", "delete": ""}
            ),
            "href": href,
            "id": id_text(doc_id),
            "reachable": reachable,
            "deleted": gone,
            "inline": edit,
        }
        if self.ask.mode == "table":
            cells = [
                self.cells.cell(document, c, doc_id, reachable=reachable)
                for c in self.columns
            ]
            self.rows.append(
                {
                    **entry,
                    "edits": [
                        edit.get(c) if "." not in c else None
                        for c in self.columns
                    ],
                    "cells": cells,
                    "links": [c in self.linked for c in self.columns],
                }
            )
            return
        node = outline(
            dict(document),
            ref_href=reference_links(self.request, self.root, self.names),
        )
        for name, offered in edit.items():
            if offered.get("unset"):
                unset_cell = Cell("not set", "neutral", "(not set)")
                node.children.append(
                    (name, Node("scalar", cell=unset_cell, json=unset_cell))
                )
        self.cards.append({**entry, "node": node})

    def order_columns(self, found: Any) -> None:
        """Without a choice or a list of the model, follow the first document."""
        view = self.view
        if (
            not self.chosen
            and not (view is not None and view.list_display)
            and found.documents
        ):
            seen = {k: i for i, k in enumerate(found.documents[0])}
            self.columns.sort(
                key=lambda c: seen.get(c.split(".")[0], len(seen))
            )

    async def read(self) -> None:
        """The documents of the page, and how many match."""
        service = self.service
        wider = self.show_deleted
        self.estimated = await service.estimated_count(
            self.collection, with_deleted=wider
        )
        if self.bad_query:
            return
        try:
            found = await service.find(
                self.collection,
                self.flt,
                sort=self.order,
                limit=self.size,
                skip=(self.page - 1) * self.size,
                with_deleted=wider,
            )
            self.truncated = found.truncated
            self.notes = [*found.notes, *found.warnings]
            self.order_columns(found)
            if self.ask.mode == "table":
                await self.cells.load_labels(
                    service, list(found.documents), self.pages.named_by
                )
            if self.can_edit:
                self.too_large = too_large_note(service)
                self.whole = await whole_for_editing(
                    service,
                    self.collection,
                    found.documents,
                    TableCells.key,
                    with_deleted=wider,
                )
            for document in found.documents:
                self.add(document)
            if self.flt:
                self.matching = await service.count(
                    self.collection, self.flt, with_deleted=wider
                )
                self.exact = True
        except (AccessError, PyMongoError) as problem:
            self.problems.append(describe_error(problem))

    # ------------------------------------------------------------ the links

    def without(self, *names: str) -> list[tuple[str, str]]:
        return [p for p in self.keep if p[0] not in names]

    def with_page(self, number: int) -> str:
        params = self.without("page")
        if number > 1:
            params.append(("page", str(number)))
        return link(self.request, self.path, params)

    def with_sort(self, new: list[tuple[str, int]]) -> str:
        params = self.without("sort", "page")
        if new:
            params.append(("sort", sort_text(new)))
        return link(self.request, self.path, params)

    def sorted_by(self, keys: list[tuple[str, int]], column: str) -> str:
        """A click on a header: up, then down, then off, other keys stay."""
        way = dict(keys).get(column)
        if way is None:
            return self.with_sort([*keys, (column, 1)])
        if way > 0:
            return self.with_sort(
                [(n, -1 if n == column else w) for n, w in keys]
            )
        return self.with_sort([k for k in keys if k[0] != column])

    def sort_parts(self) -> dict[str, Any]:
        """The sort chips and the column headers."""
        keys = sort_keys(self.ask.sort)
        chips = [
            {
                "n": index,
                "field": name,
                "way": "desc" if way < 0 else "asc",
                "flip": self.with_sort(
                    [(n, -w if n == name else w) for n, w in keys]
                ),
                "remove": self.with_sort([k for k in keys if k[0] != name]),
            }
            for index, (name, way) in enumerate(keys, 1)
        ]
        header = [
            {
                "name": c,
                "sort": self.sorted_by(keys, c),
                "mark": {1: "↑", -1: "↓"}.get(dict(keys).get(c, 0), ""),
            }
            for c in self.columns
        ]
        return {"sort_chips": chips, "columns": header}

    def condition_chips(self) -> list[dict[str, Any]]:
        return [
            {
                "label": c.label(),
                "field": c.field,
                "op": OPS.get(c.op, c.op),
                "value": c.value,
                "remove": link(
                    self.request,
                    self.path,
                    [p for p in self.keep if p != ("f", c.text())],
                ),
            }
            for c in self.conditions
        ]

    def field_choices(self) -> list[str]:
        if self.root is None:
            return []
        return field_paths(self.root)[:FIELD_CHOICES]

    def all_fields(self) -> list[str]:
        """Every field path, for the sort box."""
        if self.root is None:
            return []
        return field_paths(self.root)

    def links(self) -> dict[str, Any]:
        """The addresses of the page: views, sorting, columns, export."""
        request, path = self.request, self.path
        picked = self.without("cols", "page")
        return {
            "path": link(request, path, []),
            "view_urls": {
                m: link(
                    request,
                    path,
                    self.without("view", "page")
                    + ([("view", m)] if m != "list" else []),
                )
                for m in VIEWS
            },
            "keep_no_sort": self.without("sort", "page"),
            "reset_url": link(
                request,
                path,
                [p for p in self.keep if p[0] == "view" or p[0] == "size"],
            ),
            "column_choices": [
                {
                    "path": p,
                    "depth": p.count("."),
                    "checked": p in self.columns,
                }
                for p in ["_id", *self.field_choices()]
            ],
            "keep_no_cols": picked,
            "default_columns_url": link(request, path, picked),
            "keep": [p for p in self.keep if p[0] != "raw"],
            "export_urls": {
                kind: link(
                    request,
                    path + "/export",
                    [*self.without("page", "view"), ("format", kind)],
                )
                for kind in EXPORT_FORMATS
            },
            "plan_url": link(request, f"{path}/plan", self.without("page")),
            "action_url": link(request, path + "/action"),
            "new_url": link(request, path + "/new"),
            "keep_no_q": self.without("q", "page"),
            "delete_pick_url": link(request, path + "/delete", []),
            "deleted_toggle_url": link(
                request,
                path,
                [p for p in self.keep if p[0] not in ("deleted", "page")]
                + ([] if self.show_deleted else [("deleted", "1")]),
            ),
        }

    async def powers(self) -> dict[str, Any]:
        """What this person may do here: insert, change, delete, run actions."""
        request, view = self.request, self.view
        held = await collection_rights(self.service, self.collection)
        filtered = [p for p in self.keep if p[0] in ("f", "raw", "q")]
        can_act = Right.EDIT in held
        return {
            "can_insert": Right.CREATE in held,
            "can_delete": Right.DELETE in held and bool(filtered),
            "can_delete_rows": Right.DELETE in held,
            "delete_url": link(request, self.path + "/delete", filtered),
            "actions": [
                {"name": action_name(a), "label": action_label(a)}
                for a in (view.actions if view is not None else ())
            ]
            if can_act
            else [],
        }

    async def quick(self) -> list[dict[str, Any]]:
        if self.view is None:
            return []
        return await quick_filters(
            self.service,
            self.collection,
            self.view,
            self.keep,
            self.path,
            self.request,
        )

    async def context(self, flash: str | None) -> dict[str, Any]:
        """The values the template of the list page is drawn from."""
        view, ask = self.view, self.ask
        shown = len(self.rows or self.cards)
        start = (self.page - 1) * self.size + 1
        return {
            "collection": self.collection,
            "tab": "documents",
            "tabs": tab_links(self.request, self.collection),
            "mode": ask.mode,
            "soft": self.soft,
            "deleted_key": self.deleted_key,
            "inline_url": link(self.request, self.path + "/inline")
            if self.can_edit
            else "",
            "show_deleted": self.show_deleted,
            "cards": self.cards,
            "summary_of": summary_of,
            "class_key": view.class_key if view is not None else None,
            "literal": json_literal,
            "sort_fields": ["_id", *self.all_fields()],
            "sort": ask.sort or "",
            "custom_columns": bool(self.chosen),
            "rows": self.rows,
            "chips": self.condition_chips(),
            "raw": ask.raw or "",
            "fields": self.field_choices(),
            "field_ops_json": json.dumps(field_ops_map(self.root)),
            "date_fields_json": json.dumps(date_field_paths(self.root)),
            "ops": OPS,
            "problems": self.problems,
            "notes": self.notes,
            "estimated": self.estimated,
            "matching": self.matching,
            "exact": self.exact,
            "first": start if shown else 0,
            "last": start + shown - 1 if shown else 0,
            "prev_url": self.with_page(self.page - 1)
            if self.page > 1
            else None,
            "next_url": self.with_page(self.page + 1)
            if self.truncated
            else None,
            "export_limit": self.service.policy.max_limit,
            "can_export": Right.EXPORT in self.service.rights(self.collection),
            "database": self.service.database.name,
            "searchable": view is not None and bool(view.search_fields),
            "q": self.q,
            "quick": await self.quick(),
            "flash": FLASH.get(flash or ""),
            **self.sort_parts(),
            **self.links(),
            **await self.powers(),
        }


class InsideView:
    """A nested value of a document, drawn on a page of its own."""

    def __init__(self, request: Request, base: str, path: str) -> None:
        self.request = request
        self.base = base
        self.path = path

    def way_in(self, sub: str, item: Any) -> str | None:
        if isinstance(item, DBRef):
            return link(
                self.request,
                doc_path(item.collection, item.id),
            )
        if isinstance(item, Mapping | list | tuple) and item:
            return link(self.request, self.base + "/in", [("path", sub)])
        return None

    def cell(self, sub: str, item: Any) -> dict[str, Any]:
        return {
            "cell": describe(item, table=True),
            "drill": self.way_in(sub, item),
        }

    def at(self, *keys: Any) -> str:
        tail = ".".join(encode_path_segment(str(key)) for key in keys)
        return f"{self.path}.{tail}" if self.path else tail

    def shape(self, value: Any) -> dict[str, Any]:
        """How the value is laid out: a table, pairs, or one value."""
        if isinstance(value, list | tuple) and value:
            elements = list(value)
            if all(isinstance(e, Mapping) for e in elements):
                columns, rows = self.mapping_rows(elements)
            else:
                columns, rows = self.plain_rows(elements)
            return {
                "shape": "table",
                "columns": columns,
                "rows": rows,
                "more": max(0, len(elements) - DRILL_ROWS),
            }
        if isinstance(value, Mapping) and value:
            return {
                "shape": "pairs",
                "columns": [],
                "rows": [
                    {"key": str(key), "cell": self.cell(self.at(key), item)}
                    for key, item in list(value.items())[:DRILL_ROWS]
                ],
                "more": max(0, len(value) - DRILL_ROWS),
            }
        return {"shape": "value", "columns": [], "rows": [], "more": 0}

    def mapping_rows(
        self, elements: list[Any]
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """A list of objects: one column per key, one row per object."""
        columns: list[str] = []
        for element in elements[:DRILL_ROWS]:
            for key in element:
                if str(key) not in columns:
                    columns.append(str(key))
        columns = columns[:MAX_DRILL_COLUMNS]
        rows = [
            {
                "index": index,
                "url": self.way_in(self.at(index), element),
                "cells": [
                    self.cell(self.at(index, c), element.get(c))
                    for c in columns
                ],
            }
            for index, element in enumerate(elements[:DRILL_ROWS])
        ]
        return columns, rows

    def plain_rows(
        self, elements: list[Any]
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """A list of plain values: one column, one row per value."""
        rows = [
            {
                "index": index,
                "url": None,
                "cells": [self.cell(self.at(index), element)],
            }
            for index, element in enumerate(elements[:DRILL_ROWS])
        ]
        return ["value"], rows


def history_of(
    entries: list[JournalEntry], people: Mapping[str, str]
) -> list[dict[str, Any]]:
    """The rows of the history tab; `people` names the persons by id. A
    damaged row is one flagged line with its id."""
    return [
        {
            "at": "unknown",
            "user": "",
            "action": f"row {entry.damaged_row()}",
            "via": "",
            "token": None,
            "status": DAMAGED_ROW,
            "status_kind": "bad",
            "changes": [],
        }
        if entry.damaged_row() is not None
        else {
            "at": describe(entry.at).text,
            "user": person_name(entry.user or "local owner", people),
            "action": entry.action,
            "via": entry.via,
            "token": entry.token,
            "status": status_word(entry),
            "status_kind": status_kind(entry.status),
            "changes": [
                {"name": name} for name in entry.detail.get("changes", {})
            ],
        }
        for entry in entries
    ]


class BrowsePages:
    """The handlers of these pages, one method each."""

    def __init__(self, state: AdminState, render: Render) -> None:
        self.state = state
        self.render = render
        self.open_collection = opener(state, render)

    def named_by(self, collection: str) -> str | None:
        """The field the model of a collection chose to name its documents."""
        view = self.state.models.view(collection)
        field: str | None = None if view is None else view.document_label
        return field

    async def schema_root(self, service: DataService, collection: str) -> Any:
        try:
            return service.declared(collection).root
        except (AccessError, PyMongoError):
            return None

    # ------------------------------------------------------------ the table

    async def documents(
        self,
        request: Request,
        collection: str,
        page: int = 1,
        size: int | None = None,
        sort: str | None = None,
        f: Annotated[list[str] | None, Query()] = None,
        raw: str | None = None,
        q: str = "",
        field: str | None = None,
        op: str | None = None,
        value: str = "",
        sort_field: str | None = None,
        sort_dir: str = "asc",
        flash: str | None = None,
        cols: Annotated[list[str] | None, Query()] = None,
        view_as: Annotated[str, Query(alias="view")] = "list",
        deleted: bool = False,
    ) -> Any:
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        raw_filters = f or []
        try:
            check_filter_conditions(raw_filters)
        except FilterError as error:
            return await self.render(
                request,
                "error.html",
                status=400,
                heading="Too many filter conditions",
                message=describe_error(error),
                back=link(request, f"/c/{quote(collection, safe='')}"),
                back_text=f"Back to {collection}",
            )
        ask = ListRequest(
            deleted=deleted,
            page=page,
            size=size,
            sort=sort,
            f=raw_filters,
            raw=raw,
            q=q,
            cols=cols or [],
            mode=view_as if view_as in VIEWS else "list",
        )
        table = TableListing(self, request, service, collection, ask)
        again = table.redirect(field, op, value, sort_field, sort_dir)
        if again is not None:
            return again
        await table.prepare()
        await table.read()
        return await self.render(
            request, "documents.html", **await table.context(flash)
        )

    async def inside(
        self, request: Request, collection: str, doc_id: str, path: str = ""
    ) -> Any:
        """A nested value of a document on a page of its own, as a table."""
        doc_id = decode_doc_id(doc_id)
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        base = doc_path(collection, doc_id)
        try:
            validate_inside_path(path)
        except PathError as error:
            return await self.render(
                request,
                "error.html",
                status=400,
                heading="This path cannot be shown",
                message=describe_error(error),
                back=link(request, base),
                back_text="Back to the document",
            )
        try:
            document = await fetch_document(
                service, collection, doc_id, whole_strings=False
            )
        except (AccessError, PyMongoError) as error:
            return await self.render(
                request,
                "error.html",
                status=400,
                heading="This cannot be shown",
                message=describe_error(error),
            )
        if document is None:
            return await self.render(
                request,
                "error.html",
                status=404,
                heading="There is no such document",
                message="It may have been deleted, or it is outside what "
                "you may see.",
                back=link(request, f"/c/{quote(collection, safe='')}"),
                back_text=f"Back to {collection}",
            )
        try:
            value = dig(dict(document), path)
        except PathError as error:
            return await self.render(
                request,
                "error.html",
                status=404,
                heading="There is nothing at this path",
                message=describe_error(error),
                back=link(request, base),
                back_text="Back to the document",
            )

        view = InsideView(request, base, path)
        return await self.render(
            request,
            "inside.html",
            collection=collection,
            doc_id=doc_id,
            **view.shape(value),
            value=view.cell(path, value),
            target=view.way_in(path, value)
            if isinstance(value, DBRef)
            else None,
            steps=[
                {
                    "label": c.label,
                    "url": link(request, base + "/in", [("path", c.path)]),
                }
                for c in crumbs(path)
            ],
            collection_url=link(request, f"/c/{quote(collection, safe='')}"),
            document_url=link(request, base),
            path=path,
        )

    async def export(
        self,
        request: Request,
        collection: str,
        fmt: Annotated[str, Query(alias="format")] = "json",
        f: Annotated[list[str] | None, Query()] = None,
        raw: str | None = None,
        q: str = "",
        sort: str | None = None,
        cols: Annotated[list[str] | None, Query()] = None,
        ids: Annotated[list[str] | None, Query()] = None,
        deleted: bool = False,
    ) -> Any:
        """What the list shows, up to the limit of the policy, as a file."""
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        refused = check_right(service, collection, Right.EXPORT)
        if refused is not None:
            return await self.render(
                request,
                "error.html",
                status=403,
                heading="This is not allowed here",
                message=refused,
            )
        if fmt not in EXPORT_FORMATS:
            return Response(
                f"the format is one of: {', '.join(EXPORT_FORMATS)}",
                status_code=400,
                media_type="text/plain",
            )
        view = self.state.models.view(collection)
        root = await self.schema_root(service, collection)
        flt, _, order, bad_query = listing(
            view,
            root,
            f or [],
            raw,
            search_text(q),
            sort,
            id_types(self.state.models.views),
        )
        if bad_query:
            return Response(
                bad_query, status_code=400, media_type="text/plain"
            )
        try:
            if ids:
                flt = combine(flt, picked_filter(service, collection, ids))
            found = await service.find(
                collection,
                flt,
                sort=order,
                limit=service.policy.max_limit,
                with_deleted=shows_deleted(service, collection, deleted),
                whole_strings=True,
            )
        except (FilterError, AccessError, PyMongoError) as error:
            return Response(
                describe_error(error), status_code=400, media_type="text/plain"
            )
        documents = [dict(d) for d in found.documents]
        headers = {
            "content-disposition": _attachment(f"{collection}.{fmt}"),
            "x-export-truncated": "true" if found.truncated else "false",
        }
        if fmt == "json":
            body = json.dumps(
                to_ejson(documents, typed=True), indent=2, ensure_ascii=False
            )
            return Response(
                body, media_type="application/json", headers=headers
            )
        columns = [
            c
            for c in (cols or [])
            if c == "_id"
            or (root is not None and find_field(root, c) is not None)
        ] or default_list_columns(view, root)
        if not cols and documents and not (view and view.list_display):
            seen = {k: i for i, k in enumerate(documents[0])}
            columns.sort(key=lambda c: seen.get(c.split(".")[0], len(seen)))
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow([csv_cell(c) for c in columns])
        for document in documents:
            writer.writerow([csv_cell(get_path(document, c)) for c in columns])
        return Response(
            out.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers=headers,
        )

    async def peek(
        self, request: Request, collection: str, doc_id: str
    ) -> Any:
        """
        The document a reference points to, as a fragment to put right under
        the link. It is read like any page of the document (the same policy,
        the same rights), and its own references open the same way.
        """
        problem: str | None = None
        document: Mapping[str, Any] | None = None
        doc_id = decode_doc_id(doc_id)
        service, _ = await self.open_collection(request, collection)
        if service is None:
            problem = "cannot be shown"
        else:
            try:
                document = await fetch_document(
                    service, collection, doc_id, whole_strings=False
                )
            except (AccessError, PyMongoError, ValueError):
                problem = "cannot be shown"
            else:
                if document is None:
                    problem = "missing"
        if service is None or document is None:
            return await self.render(
                request, "peek.html", fragment=True, problem=problem
            )
        root = await self.schema_root(service, collection)
        known = await service.collection_names()
        found = dict(document)
        return await self.render(
            request,
            "peek.html",
            fragment=True,
            problem=None,
            collection=collection,
            short=id_text(found.get("_id", doc_id))[:8],
            label=label_of(found, self.named_by(collection)),
            open_url=link(
                request,
                doc_path(collection, doc_id),
            ),
            node=outline(
                found, ref_href=reference_links(request, root, known)
            ),
            summary_of=summary_of,
        )

    async def plan(
        self,
        request: Request,
        collection: str,
        sort: str | None = None,
        f: Annotated[list[str] | None, Query()] = None,
        raw: str | None = None,
        q: str = "",
    ) -> Any:
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        root = await self.schema_root(service, collection)
        flt, _, order, error = listing(
            self.state.models.view(collection),
            root,
            f or [],
            raw,
            search_text(q),
            sort,
            id_types(self.state.models.views),
        )
        how, name = "unknown", None
        if not error:
            stages: list[dict[str, Any]] = [{"$match": flt}]
            if order:
                stages.append({"$sort": order})
            try:
                plan = parse_explain(
                    (await service.explain(collection, stages)).plan
                )
                how = plan.scan
                name = plan.indexes[0] if plan.indexes else None
            except (AccessError, PyMongoError):
                how = "unknown"
        return await self.render(
            request, "plan.html", fragment=True, how=how, index=name
        )

    # ---------------------------------------------------------- a document

    async def link_names(
        self, service: DataService, lines: list[Any]
    ) -> dict[tuple[str, Any], str]:
        """The names that the links of a document show."""
        wanted: dict[str, dict[Any, Any]] = {}
        pairs: list[tuple[str, Any, Any]] = []
        for row in lines:
            if not row.link:
                continue
            ref_id = reference_id(row.value)
            key = TableCells.key(ref_id)
            wanted.setdefault(row.link, {})[key] = ref_id
            pairs.append((row.link, row.cell.full, key))
        loaded = await load_reference_labels(service, wanted, self.named_by)
        return {
            (target, full): loaded.get((target, key), "")
            for target, full, key in pairs
        }

    def document_rows(
        self,
        lines: list[Any],
        names: dict[tuple[str, Any], str],
        doc_id: str,
        here: str,
        base: str,
        collection: str,
    ) -> list[dict[str, Any]]:
        """The rows of the fields view."""
        rows: list[dict[str, Any]] = []
        trail: list[str] = []
        for row in lines:
            del trail[row.depth :]
            trail.append(row.key)
            inside = join_path(trail)
            dot_path = ".".join(trail)
            container = isinstance(row.value, Mapping | list | tuple)
            rows.append(
                {
                    "depth": row.depth,
                    "key": row.key,
                    "path": dot_path,
                    "cell": row.cell,
                    "parts": summary_parts(row.value),
                    "count": (
                        len(row.value)
                        if isinstance(row.value, list | tuple)
                        else None
                    ),
                    "inside": (
                        f"{here}/d/{encode_doc_id(doc_id)}/in?"
                        f"path={quote(inside, safe='')}"
                        if container and row.value and not row.link
                        else None
                    ),
                    "download": (
                        f"{here}/d/{encode_doc_id(doc_id)}/file?"
                        f"path={quote(inside, safe='')}"
                        if row.depth == 0
                        and stored_file(row.value)
                        and self.may_send(collection, inside)
                        else None
                    ),
                    "name": names.get((row.link or "", row.cell.full), ""),
                    "target": row.link,
                    "href": (
                        f"{base}{doc_path(row.link, row.cell.full)}"
                        if row.link
                        else None
                    ),
                }
            )
        return rows

    async def document(
        self,
        request: Request,
        collection: str,
        doc_id: str,
        view: str = "fields",
        flash: str | None = None,
        deleted: bool = False,
    ) -> Any:
        doc_id = decode_doc_id(doc_id)
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        soft = collection in service.soft_delete
        with_deleted = deleted and soft
        deleted_key = service.soft_delete.get(collection, DELETED_KEY)
        can_history = Right.HISTORY in service.rights(collection)
        if not can_history and view == "history":
            view = "fields"
        try:
            found = await fetch_document(
                service,
                collection,
                doc_id,
                with_deleted=with_deleted,
                whole_strings=False,
            )
        except (AccessError, PyMongoError) as problem:
            return await self.render(
                request,
                "error.html",
                status=400,
                heading="The document cannot be read",
                message=describe_error(problem),
                back=link(request, f"/c/{quote(collection, safe='')}"),
                back_text=f"Back to {collection}",
            )
        if found is None:
            return await self.render(
                request,
                "error.html",
                status=404,
                heading="There is no such document",
                message=f"{collection} has no document with the id {doc_id}.",
                back=link(request, f"/c/{quote(collection, safe='')}"),
                back_text=f"Back to {collection}",
            )
        root = await self.schema_root(service, collection)
        known = await service.collection_names()
        base = request.scope.get("root_path", "").rstrip("/")
        here = f"{base}/c/{quote(collection, safe='')}"
        lines = tree(found, root, known)
        names = await self.link_names(service, lines)
        rows = self.document_rows(lines, names, doc_id, here, base, collection)
        pretty = document_json(found)
        held = await collection_rights(service, collection)
        model = self.state.models.view(collection)
        can_edit = Right.EDIT in held and not (
            soft and row_is_marked(found, deleted_key)
        )
        editable: dict[str, dict[str, str]] = {}
        edit_note = ""
        if can_edit:
            whole = await whole_for_editing(
                service,
                collection,
                [found],
                TableCells.key,
                with_deleted=with_deleted,
            )
            source = whole.get(TableCells.key(found["_id"]), found)
            if source is None:
                edit_note = too_large_note(service)
            else:
                editable = inline_fields(
                    source,
                    model,
                    id_types(self.state.models.views),
                    enum_options(service.declared(collection).root),
                    lookup_url=lambda target: link(
                        request, f"/c/{quote(target, safe='')}/lookup"
                    ),
                )
        for entry in rows:
            entry["edit"] = editable.get(entry["path"])
        rows += [
            {**NOT_SET, "key": name, "path": name, "edit": offered}
            for name, offered in editable.items()
            if offered.get("unset")
        ]
        if model is not None:
            rows = arranged(rows, model.fieldsets)
        journal = self.state.journal
        entries: list[JournalEntry] = []
        history_error = ""
        if journal is not None and can_history:
            try:
                entries = await journal.entries(collection, found["_id"])
            except JournalError as problem:
                history_error = describe_error(problem)
        history = (
            history_of(entries, await self.state.names())
            if view == "history"
            else []
        )
        side = (
            await side_cards(
                service, self.schema_root, collection, found, rows, known, here
            )
            if view not in ("json", "history")
            else {"owners": [], "referrers": []}
        )
        gone = soft and row_is_marked(found, deleted_key)
        return await self.render(
            request,
            "document.html",
            collection=collection,
            collection_url=f"{base}/c/{quote(collection, safe='')}",
            doc_id=doc_id,
            gone=gone,
            edit_note=edit_note,
            inline_url=f"{here}/inline" if can_edit else "",
            deleted_at=describe(found.get(deleted_key)).text if gone else "",
            deleted_key=deleted_key,
            deleted_query="&deleted=1" if gone else "",
            view=view if view in ("json", "history") else "fields",
            can_history=can_history,
            history=history,
            history_error=history_error,
            changes=len(entries),
            owners=side["owners"],
            referrers=side["referrers"],
            can_insert=Right.CREATE in held,
            can_delete=Right.DELETE in held,
            delete_url=f"{here}/d/{encode_doc_id(doc_id)}/delete",
            restore_url=f"{here}/d/{encode_doc_id(doc_id)}/restore",
            copy_url=f"{here}/new?copy={quote(doc_id, safe='')}",
            flash=FLASH.get(flash or ""),
            rows=rows,
            pretty=pretty,
            database=service.database.name,
        )

    def may_send(self, collection: str, path: str) -> bool:
        """A file is sent from the field that the model declares as a stored
        file; a collection without a model has no declaration to check."""
        view = self.state.models.view(collection)
        return view is None or declares_file(view.model, path)

    async def lookup(
        self,
        request: Request,
        collection: str,
        q: str = "",
        limit: int = 20,
    ) -> Any:
        service: DataService = request.scope[OPENED][1]
        clamped = max(1, min(50, limit))
        try:
            schema = service.declared(collection)
            view = self.state.models.views[collection]
            hidden = _hidden_lookup_fields(schema, view)
            needle = search_text(q)
            flt = _lookup_filter(
                needle,
                collection,
                schema,
                view,
                hidden,
                id_types(self.state.models.views),
            )
            if flt is None:
                return JSONResponse({"items": []})
            found = await service.find(collection, flt, limit=clamped)
        except AccessError as error:
            return JSONResponse(
                {"error": describe_error(error)}, status_code=403
            )
        doc_label = (
            view.document_label
            if view.document_label
            and view.document_label.split(".", 1)[0] not in hidden
            else None
        )
        items = [
            {
                "id": id_text(doc["_id"]),
                "label": label_of(
                    {k: v for k, v in doc.items() if k not in hidden},
                    doc_label,
                )
                or id_text(doc["_id"]),
            }
            for doc in found.documents
        ]
        return JSONResponse({"items": items})

    async def stored_file_download(
        self, request: Request, collection: str, doc_id: str, path: str = ""
    ) -> Any:
        doc_id = decode_doc_id(doc_id)
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        try:
            found = await fetch_document(
                service, collection, doc_id, whole_strings=False
            )
        except (AccessError, PyMongoError):
            return PlainTextResponse("the document cannot be read", 400)
        named = (
            file_at(found, path)
            if found is not None and self.may_send(collection, path)
            else None
        )
        if named is None:
            return PlainTextResponse("there is no such file", 404)
        return await send_file(service.database, collection, *named)


def _hidden_lookup_fields(schema: Any, view: ModelView) -> frozenset[str]:
    """Fields that lookup must neither search nor expose in display labels."""
    hidden = {f.name for f in schema.root.fields if f.hints.sensitive}
    hidden |= {f.name for f in schema.root.fields if not view.shown(f.name)}
    hidden |= set(view.exclude)
    return frozenset(hidden)


def _lookup_filter(
    needle: str,
    collection: str,
    schema: Any,
    view: ModelView,
    hidden: frozenset[str],
    ids: IdTypes,
) -> dict[str, Any] | None:
    """MongoDB filter for GET /c/{collection}/lookup?q=...; None if unmatchable."""
    if not needle:
        return {}
    clauses: list[dict[str, Any]] = []
    try:
        parsed_id = link_value(needle, collection, ids)
    except (FilterError, ValueError, InvalidId, TypeError):
        parsed_id = None
    if parsed_id is not None:
        clauses.append({"_id": parsed_id})
    if view.search_fields:
        fields = [
            f for f in view.search_fields if f.split(".", 1)[0] not in hidden
        ]
    else:
        declared_names = {f.name for f in schema.root.fields}
        candidates = (
            (view.document_label, *LABEL_FIELDS)
            if view.document_label
            else LABEL_FIELDS
        )
        fields = [
            f
            for f in dict.fromkeys(candidates)
            if f.split(".", 1)[0] in declared_names
            and f.split(".", 1)[0] not in hidden
        ]
    text_filter = search_filter(fields, needle)
    if text_filter:
        clauses.extend(text_filter["$or"])
    if not clauses:
        return None
    return clauses[0] if len(clauses) == 1 else {"$or": clauses}


def add_browse_routes(app: FastAPI, state: AdminState, render: Render) -> None:
    pages = BrowsePages(state, render)
    app.get("/c/{collection}/lookup", response_model=None)(pages.lookup)
    app.get(
        "/c/{collection}", response_class=HTMLResponse, response_model=None
    )(pages.documents)
    app.get(
        "/c/{collection}/d/{doc_id}/in",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.inside)
    app.get("/c/{collection}/export", response_model=None)(pages.export)
    app.get(
        "/c/{collection}/d/{doc_id}/peek",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.peek)
    app.get(
        "/c/{collection}/plan",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.plan)
    app.get(
        "/c/{collection}/d/{doc_id}",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.document)
    app.get("/c/{collection}/d/{doc_id}/file", response_model=None)(
        pages.stored_file_download
    )
