"""
The analysis page of a model: put steps together, see the result as a table
and bars, and see the Python and the pipeline behind it.

The steps live in the address, so an analysis is a link. The data is read
through the data service like everything else.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import quote

from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from markupsafe import Markup
from pymongo.errors import PyMongoError

from beanie import charts
from beanie._cells import describe
from beanie.exceptions import (
    AccessError,
    AnalysisError,
    BeanieError,
    ChartError,
    JournalError,
    MalformedQueryError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._service import DataService
from beanie.platform.admin._analysis import (
    FUNCTIONS,
    JOINS,
    KINDS,
    Built,
    Step,
    build,
    parse_step,
    parse_steps,
)
from beanie.platform.admin._browse import (
    OPS,
    date_field_paths,
    field_ops_map,
    field_paths,
    get_path,
    highlight_json,
    highlight_python,
    type_pill,
)
from beanie.platform.admin._common import (
    Render,
    capped,
    link,
    open_names,
    opener,
    tab_links,
)
from beanie.platform.admin._editing import document_json
from beanie.platform.admin._notebooks import cannot_draw
from beanie.platform.admin._shell import (
    keeper_of,
    saved_address,
)
from beanie.platform.explore._cost import Cost, assess, parse_explain
from beanie.platform.introspection._ir import ObjectType

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

RESULT_ROWS = 100
VIEWS = ("result", "python", "pipeline")
SHOWS = (
    "table",
    "bar",
    "barh",
    "line",
    "area",
    "scatter",
    "histogram",
    "heatmap",
)
SHOW_LABELS: dict[str, str] = {
    "table": "Table",
    "bar": "Bar",
    "barh": "Horizontal bar",
    "line": "Line",
    "area": "Area",
    "scatter": "Scatter",
    "histogram": "Histogram",
    "heatmap": "Heatmap",
}
ANALYSIS_CHART_ID = "analysis-chart"


def axes_for(
    built: Built | None,
    columns: list[str],
    show: str,
    x: str,
    y: str,
    value: str = "",
) -> tuple[str, str, str, str | None]:
    """The columns drawn as x, y, and value, and what is wrong with the choice."""
    if show == "table":
        return "", "", "", None
    if show == "histogram":
        if built is not None and not x:
            x = (
                built.measures[0]
                if built.measures
                else (built.by[0] if built.by else "")
            )
        if not x:
            return x, "", "", "A histogram needs a numeric column."
        if x not in columns:
            return x, "", "", f"The result has no column '{x}' to draw."
        return x, "", "", None
    if show == "heatmap":
        if built is not None:
            x = x or (built.by[0] if built.by else "")
            y = y or (built.by[1] if len(built.by) > 1 else "")
            value = value or (built.measures[0] if built.measures else "")
        if not x or not y or not value:
            return x, y, value, "A heatmap needs x, y, and value columns."
        for name in (x, y, value):
            if name not in columns:
                return (
                    x,
                    y,
                    value,
                    f"The result has no column '{name}' to draw.",
                )
        return x, y, value, None
    if built is not None:
        x = x or (built.by[0] if built.by else "")
        y = y or (built.measures[0] if built.measures else "")
    if not x or not y:
        return (
            x,
            y,
            "",
            "A chart needs a group step with a number to measure.",
        )
    for name in (x, y):
        if name not in columns:
            return x, y, "", f"The result has no column '{name}' to draw."
    return x, y, "", None


def render_chart(
    rows: list[dict[str, Any]],
    show: str,
    x: str,
    y: str,
    value: str,
) -> tuple[Markup | None, str | None]:
    """Draw the chosen chart with `beanie.charts`, or return a readable reason."""
    if show == "table":
        return None, None
    if not rows:
        return None, "A chart needs at least one row to draw."
    try:
        if show == "bar":
            drawn = charts.bar(rows, x, y, title=f"{y} by {x}")
        elif show == "barh":
            drawn = charts.barh(rows, x, y, title=f"{y} by {x}")
        elif show == "line":
            drawn = charts.line(rows, x, y, title=f"{y} by {x}")
        elif show == "area":
            drawn = charts.area(rows, x, y, title=f"{y} by {x}")
        elif show == "scatter":
            drawn = charts.scatter(rows, x, y, title=f"{y} vs {x}")
        elif show == "histogram":
            drawn = charts.histogram(rows, x, title=f"Distribution of {x}")
        elif show == "heatmap":
            drawn = charts.heatmap(
                rows, x, y, value, title=f"{value} by {x} and {y}"
            )
        else:
            return None, None
    except ChartError as error:
        return None, cannot_draw(SHOW_LABELS[show].lower(), error)
    except BeanieError as error:
        return None, describe_error(error)
    return Markup(drawn.html(id=ANALYSIS_CHART_ID)), None


def _chart_python(
    python_text: str, show: str, x: str, y: str, value: str
) -> str:
    """Attach the runnable `beanie.charts` call for the chosen chart."""
    if show == "histogram":
        call = f"chart.histogram(rows, x={json.dumps(x)})"
    elif show == "heatmap":
        call = (
            f"chart.heatmap(rows, x={json.dumps(x)}, "
            f"y={json.dumps(y)}, value={json.dumps(value)})"
        )
    else:
        call = f"chart.{show}(rows, x={json.dumps(x)}, y={json.dumps(y)})"
    return (
        f"from beanie import charts as chart\n{python_text.rstrip()}\n\n"
        f"{call}\n"
    )


def _show_detail(show: str, x: str, y: str, value: str) -> str:
    label = SHOW_LABELS.get(show, show.capitalize())
    if show == "table":
        return label
    if show == "histogram":
        return f"{label}: {x}" if x else label
    if show == "heatmap":
        return (
            f"{label}: {value} by {x} and {y}"
            if (x and y and value)
            else label
        )
    if show == "scatter":
        return f"{label}: {y} vs {x}" if (x and y) else label
    return f"{label}: {y} by {x}" if (x and y) else label


async def read_cost(
    service: Any, collection: str, pipeline: list[Any]
) -> Cost | None:
    """What the server says the pipeline reads. It only informs the footer,
    so a refusal or a failure of the question leaves it out."""
    try:
        explained = await service.explain(collection, pipeline)
        return assess(
            parse_explain(explained.plan),
            documents=explained.documents,
            available=explained.indexes,
            warn_at=service.policy.scan_warn_docs,
        )
    except (AccessError, PyMongoError):
        return None


@dataclass
class Outcome:
    """What one visit to the analysis page worked out from the steps."""

    steps: list[Step] = field(default_factory=list)
    built: Built | None = None
    rows: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    cost: Cost | None = None
    truncated: bool = False
    seconds: float = 0.0

    def columns(self) -> list[str]:
        """The group keys first, then group measures, then every key the rows have."""
        found: list[str] = (
            list(self.built.by) if self.built is not None else []
        )
        if self.built is not None:
            for measure in self.built.measures:
                if measure not in found:
                    found.append(measure)
        for row in self.rows:
            for key in row:
                if key not in found:
                    found.append(key)
        return found

    def pipeline_text(self) -> str:
        if self.built is None:
            return ""
        return document_json(self.built.pipeline)


class AnalysisPages:
    """The handlers of these pages, one method each."""

    def __init__(self, state: AdminState, render: Render) -> None:
        self.state = state
        self.render = render
        self.open_collection = opener(state, render)

    def max_rows(self) -> int:
        """The largest Rows value of a limit step (`[admin] analysis_max_rows`)."""
        return int(self.state.config.analysis_max_rows)

    async def roots_for(
        self,
        service: Any,
        steps: list[Step],
        collection: str,
    ) -> tuple[dict[str, ObjectType | None], dict[str, Any]]:
        """Schemas and models for the collection and for what it joins."""
        visible = await service.collection_names()
        models: dict[str, Any] = {}
        for name, view in self.state.models.views.items():
            if name in visible:
                models[name] = view
        wanted = {collection}
        wanted.update(s.args[0] for s in steps if s.kind == "join")
        roots: dict[str, ObjectType | None] = {}
        for name in wanted:
            if name in models:
                roots[name] = service.declared(name).root
        return roots, models

    def tab_url(
        self,
        request: Request,
        path: str,
        steps: list[str],
        view: str,
        shown: Mapping[str, str],
    ) -> str:
        params = [("s", t) for t in steps]
        if view != "result":
            params.append(("view", view))
        if shown.get("show", "table") != "table":
            params.extend((k, v) for k, v in shown.items() if v)
        return link(request, path, params)

    async def save_analysis(
        self,
        request: Request,
        collection: str,
        name: Annotated[str, Form()] = "",
        s: Annotated[list[str] | None, Form()] = None,
    ) -> Any:
        """Keep the pipeline of the steps as a saved query, then open it on
        the query page."""
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal

        async def refuse(reason: str) -> Any:
            return await self.render(
                request,
                "error.html",
                status=400,
                heading="The analysis was not saved",
                message=reason,
            )

        model = self.state.models.views[collection]
        if not name.strip():
            return await refuse("Give the analysis a name.")
        try:
            steps = parse_steps(list(s or []), self.max_rows())
            if not steps:
                return await refuse("There is nothing to save: add a step.")
            roots, models = await self.roots_for(service, steps, collection)
            built = build(model, steps, roots, models)
            service.require_query(collection, roots)
            await self.state.ensure(request)
            opened = await open_names(service)
            store = self.state.saved_store(request)
            keeper = keeper_of(request, opened)
            await service.save_saved_query(
                store,
                name=name.strip(),
                query={"collection": collection, "pipeline": built.pipeline},
                collection=collection,
                description="Saved from the analysis of " + collection,
                owner=keeper["user"],
                owner_name=keeper["owner_name"],
                on=opened,
            )
            await self.state.saved_changed()
        except (
            AnalysisError,
            MalformedQueryError,
            AccessError,
            JournalError,
        ) as error:
            return await refuse(describe_error(error))
        return RedirectResponse(
            link(
                request,
                f"/c/{quote(collection, safe='')}/query",
                [
                    (
                        "use",
                        saved_address(
                            store,
                            request,
                            name,
                            opened,
                        ),
                    )
                ],
            ),
            status_code=303,
        )

    def new_step(
        self,
        request: Request,
        path: str,
        texts: list[str],
        add: str | None,
        tail: list[str],
        problems: list[str],
    ) -> RedirectResponse | None:
        """A step from the form goes into the address, if it is a good one."""
        if not add:
            return None
        parts = list(tail)
        while parts and not parts[-1].strip():
            parts.pop()
        try:
            new = parse_step(
                "|".join([add.strip().lower(), *parts]), self.max_rows()
            )
            parse_steps([*texts, new.text()], self.max_rows())
        except AnalysisError as error:
            problems.append(describe_error(error))
            return None
        return RedirectResponse(
            link(request, path, [("s", t) for t in [*texts, new.text()]]),
            status_code=303,
        )

    def edit_step(
        self,
        request: Request,
        path: str,
        texts: list[str],
        edit: int | None,
        kind: str | None,
        tail: list[str],
        problems: list[str],
        *,
        view: str,
        shown: Mapping[str, str],
    ) -> RedirectResponse | None:
        """Replace one step in place and redirect, preserving step order."""
        if edit is None or not kind:
            return None
        if not 0 <= edit < len(texts):
            problems.append("That step is no longer in the analysis.")
            return None
        parts = list(tail)
        while parts and not parts[-1].strip():
            parts.pop()
        try:
            updated = parse_step(
                "|".join([kind.strip().lower(), *parts]), self.max_rows()
            )
            replaced = list(texts)
            replaced[edit] = updated.text()
            parse_steps(replaced, self.max_rows())
        except AnalysisError as error:
            problems.append(describe_error(error))
            return None
        return RedirectResponse(
            self.tab_url(request, path, replaced, view, shown),
            status_code=303,
        )

    async def read_rows(
        self,
        service: DataService,
        collection: str,
        outcome: Outcome,
    ) -> None:
        """The first rows of the answer, or of the collection if no step."""
        built = outcome.built
        if built is not None and built.pipeline:
            outcome.cost = await read_cost(service, collection, built.pipeline)
            found = await service.aggregate(
                collection, built.pipeline, limit=capped(service, RESULT_ROWS)
            )
            outcome.notes = [*found.notes, *found.warnings]
        else:
            found = await service.find(
                collection, {}, limit=capped(service, RESULT_ROWS)
            )
            outcome.notes = list(found.notes)
        outcome.rows = [dict(d) for d in found.documents]
        outcome.truncated = found.truncated

    async def compute(
        self,
        service: DataService,
        collection: str,
        model: Any,
        texts: list[str],
        problems: list[str],
    ) -> Outcome:
        """Read the steps, build the Frame and read its first rows."""
        outcome = Outcome()
        started = time.perf_counter()
        try:
            outcome.steps = parse_steps(texts, self.max_rows())
            roots, models = await self.roots_for(
                service, outcome.steps, collection
            )
            outcome.built = build(model, outcome.steps, roots, models)
            await self.read_rows(service, collection, outcome)
        except AnalysisError as error:
            problems.append(describe_error(error))
        except (AccessError, PyMongoError) as error:
            problems.append(describe_error(error))
        outcome.seconds = time.perf_counter() - started
        return outcome

    def step_cards(
        self, request: Request, path: str, texts: list[str], steps: list[Step]
    ) -> list[dict[str, Any]]:
        return [
            {
                "index": n,
                "kind": step.kind,
                "args": step.args,
                "label": step.label(),
                "title": step.card()[0],
                "detail": step.card()[1],
                "remove": link(
                    request,
                    path,
                    [("s", t) for i, t in enumerate(texts) if i != n],
                ),
            }
            for n, step in enumerate(steps)
        ]

    async def listed(self, service: DataService) -> list[str]:
        """
        The collections that have an analysis page for this person: only
        the ones the person may open, so a hidden collection does not show
        its name here.
        """
        return sorted(await service.collection_names())

    def model_nav(
        self, request: Request, collection: str, names: list[str]
    ) -> list[Any]:
        return [
            {
                "name": name,
                "href": link(request, f"/c/{quote(name, safe='')}/analysis"),
                "active": name == collection,
            }
            for name in names
        ]

    async def analysis(
        self,
        request: Request,
        collection: str,
        s: Annotated[list[str] | None, Query()] = None,
        view: str = "result",
        show: str = "table",
        x: str = "",
        y: str = "",
        value: str = "",
        add: str | None = None,
        edit: int | None = None,
        kind: str | None = None,
        a1: str = "",
        a2: str = "",
        a3: str = "",
        a4: str = "",
    ) -> Any:
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        path = f"/c/{quote(collection, safe='')}/analysis"
        model = self.state.models.views[collection]
        texts = list(s or [])
        problems: list[str] = []
        view = view if view in VIEWS else "result"
        show = show if show in SHOWS else "table"
        shown = {"show": show, "x": x, "y": y, "value": value}
        again = self.new_step(
            request, path, texts, add, [a1, a2, a3, a4], problems
        )
        if again is not None:
            return again
        failed_add = (
            {
                "kind": add.strip().lower(),
                "a1": a1,
                "a2": a2,
                "a3": a3,
                "a4": a4,
            }
            if add and problems
            else None
        )
        edited = self.edit_step(
            request,
            path,
            texts,
            edit,
            kind,
            [a1, a2, a3, a4],
            problems,
            view=view,
            shown=shown,
        )
        if edited is not None:
            return edited
        listed = await self.listed(service)
        outcome = await self.compute(
            service, collection, model, texts, problems
        )
        built = outcome.built
        fields = field_paths(model.schema.root)
        columns = outcome.columns()
        chart_columns = columns or fields
        table = [
            [describe(get_path(row, c), table=True) for c in columns]
            for row in outcome.rows
        ]
        x, y, value, trouble = axes_for(
            built,
            columns if outcome.rows else chart_columns,
            show,
            x,
            y,
            value,
        )
        if trouble is not None and show != "table" and outcome.rows:
            problems.append(trouble)
        chart: Markup | None = None
        chart_error: str | None = None
        if show != "table":
            if trouble is not None:
                chart_error = trouble
            else:
                chart, chart_error = render_chart(
                    outcome.rows, show, x, y, value
                )
        python_text = built.python if built is not None else ""
        if show != "table" and trouble is None and python_text:
            python_text = _chart_python(python_text, show, x, y, value)
        pills = [
            {"name": item.name, "type": pill[0], "kind": pill[1]}
            for item in model.schema.root.fields
            for pill in [type_pill(item)]
        ]
        shown = {"show": show, "x": x, "y": y, "value": value}
        join_collections = [n for n in listed if n != collection]
        join_fields: dict[str, list[str]] = {}
        for name in join_collections:
            target_view = self.state.models.views.get(name)
            if target_view is not None:
                paths = field_paths(target_view.schema.root)
                join_fields[name] = (
                    paths if "_id" in paths else ["_id", *paths]
                )
            else:
                join_fields[name] = ["_id"]
        pipeline_text = outcome.pipeline_text()
        return await self.render(
            request,
            "analysis.html",
            collection=collection,
            tab="analysis",
            tabs=tab_links(request, collection),
            path=link(request, path),
            view=view,
            show=show,
            view_urls={
                v: self.tab_url(request, path, texts, v, shown) for v in VIEWS
            },
            show_step={
                "detail": _show_detail(show, x, y, value),
                "show": show,
                "x": x,
                "y": y,
                "value": value,
            },
            show_options=[(kind, SHOW_LABELS[kind]) for kind in SHOWS],
            model_name=model.model.__name__,
            models_nav=self.model_nav(request, collection, listed),
            field_pills=pills,
            chart=chart,
            chart_error=chart_error,
            seconds=f"{outcome.seconds:.2f}",
            cost=outcome.cost,
            exact=not outcome.truncated and not outcome.notes,
            row_count=len(outcome.rows),
            notebook_url=link(request, "/notebook"),
            save_url=link(request, path + "/save"),
            notebook_title=f"Analysis of {collection}",
            steps=self.step_cards(request, path, texts, outcome.steps),
            keep=[("s", t) for t in texts],
            failed_add=failed_add,
            problems=problems,
            notes=outcome.notes,
            columns=columns,
            chart_columns=chart_columns,
            table=table,
            truncated=outcome.truncated,
            python=python_text,
            highlighted_python=highlight_python(python_text),
            pipeline=pipeline_text,
            highlighted_pipeline=highlight_json(pipeline_text),
            fields=fields,
            field_ops_json=json.dumps(field_ops_map(model.schema.root)),
            date_fields_json=json.dumps(date_field_paths(model.schema.root)),
            join_fields_json=json.dumps(join_fields),
            ops=OPS,
            kinds=KINDS,
            functions=FUNCTIONS,
            joins=JOINS,
            max_limit=self.max_rows(),
            collections=join_collections,
            database=service.database.name,
        )


def add_analysis_routes(
    app: FastAPI, state: AdminState, render: Render
) -> None:
    pages = AnalysisPages(state, render)
    app.post(
        "/c/{collection}/analysis/save",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.save_analysis)
    app.get(
        "/c/{collection}/analysis",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.analysis)
