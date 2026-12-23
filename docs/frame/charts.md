# Charts

The numbers in the examples are made up.

`beanie.charts` draws a Frame result as a chart. The charts are SVG pictures made by Beanie itself: no plotting library, no browser and no JavaScript are needed to make one. You get a picture as text, a figure for a web page, or a PNG file.

```python
from beanie import charts
```

## A first chart

A chart function takes the rows of a result (what `to_list()` returns) and the names of the columns to draw.

```python
from datetime import date

from beanie import charts

rows = [
    {"day": date(2026, 3, 1), "revenue": 120.0},
    {"day": date(2026, 3, 2), "revenue": 135.0},
    {"day": date(2026, 3, 3), "revenue": 98.0},
    {"day": date(2026, 3, 4), "revenue": 160.0},
]

chart = charts.line(rows, x="day", y="revenue", title="Revenue per day")
picture = chart.svg()
print(picture[:4])
```

```text
<svg
```

The rows come from a Frame like this (this block is shown, not run, because it needs a database):

```py
rows = await (
    Order.find()
    .frame()
    .group_by(day=Order.placed)
    .agg(revenue=agg.Sum(Order.total))
    .sort("day")
    .to_list()
)
```

The data can also be a dict of lists, or a pandas, Polars or Arrow table. A Frame can give a table of its own with `to_pandas()`, `to_polars()` and `to_arrow()`.

## The chart functions

| Function | Draws | Notes |
|---|---|---|
| `line(data, x, y)` | lines over x | `y` is one name or a list of names |
| `area(data, x, y)` | filled lines | `stack=True` stacks, `stack="percent"` stacks to 100 percent |
| `bar(data, x, y)` | vertical bars | several `y` names are grouped; `stack=True` or `"percent"` |
| `barh(data, x, y)` | horizontal bars | same arguments as `bar` |
| `histogram(data, x)` | bars of counts | `bins=20`, `accent=`, `reference=`; `hist` is the same function |
| `scatter(data, x, y)` | points | `color=` makes groups (at most 3); `size=` makes bubbles; `point_size=` sets the radius of the points |
| `heatmap(data, x, y, value)` | a grid of cells | one cell for each pair of `x` and `y` |
| `funnel(data, x, y)` | one bar for each step | `x` holds the step names, `y` the numbers; the order of the data is kept; `accent=` marks one step (the full name of the step, also a long one: names are cut only where they are drawn); a missing name is empty; small values keep their digits (`0.004`) |
| `multiples(data, x, y, by)` | one small chart for each value of `by` | all panels share one scale; `kind=` is `ChartKind.LINE` (the default), `ChartKind.AREA` or `ChartKind.BAR` (`ChartKind` is in `beanie.charts`); also supports `color=`, `accent=`, and `point_size=`; at most 36 panels, and they need room: 20 fit the default 1000 x 540, 36 need a `height` of 700 or more |

Every function also takes `title`, `subtitle`, `width` and `height` (in pixels, 200 to 4000). `line`, `area`, `bar`, `barh`, `histogram`, and `multiples` share these options where applicable:

- `color="customer"` (`line`, `area`, `bar`, `barh`, `multiples`): one series for each value of that column. Then `y` is one name. With more than eight groups the smallest are folded into one series called `Other`; a real group named `Other` among the largest raises `ChartError` (rename it). An `x` column of numbers is checked like `y`: a number beyond 1e15, an infinity or a NaN raises `ChartError` that names the column.
- `accent="orders"` (`line`, `area`, `bar`, `barh`, `histogram`, `funnel`, `multiples`): highlights one series, bin, or step in the accent color, with the others in gray.
- `highlight=(start, end)` (`line` and `area` only): a shaded band between two x values, for example `highlight=(date(2026, 1, 1), date(2026, 3, 1))` on a time axis or `highlight=(10, 20)` on a number axis. An x value of the wrong kind raises `ChartError`.
- `reference=100` (`line`, `area`, `bar`, `barh`, `histogram`): a dashed line at that value (a number or a list of numbers). In an `area` with `stack="percent"` the value must be from 0 to 100, or the call raises `ChartError`; in a stacked area a negative value moves the axis down so the line stays in the plot.

![Frame analysis and visual chart view in Beanie Admin (light theme)](../assets/screenshots/charts-analytics-light.png#only-light)
![Frame analysis and visual chart view in Beanie Admin (dark theme)](../assets/screenshots/charts-analytics-dark.png#only-dark)

## The size of the points

A chart picks the radius of its points by itself: larger when the points have room, smaller when many of them crowd the plot. A scatter of 5 or 50 points gets a radius of 8, one of 2000 points gets 4, and in between it falls smoothly. For `line` and `area`, points (shown under the pointer, for at most 120 points per series) have a radius from 3 when close to 6 when far apart. For `multiples`, panel points have a radius from 2.5 to 5, and dots are suppressed when total dots across all panels exceed 3000. A bubble chart keeps its own rule: the size column is the radius.

`scatter`, `line`, `area` and `multiples` take `point_size` to set the radius by hand: a number above 0 and at most 20, in units of the picture. `None`, the default, is the automatic size. A bubble chart does not take it. A wrong value raises a `ChartError`.

```python
orders = [{"day": day, "orders": 10 + day % 4 * 5} for day in range(1, 9)]
big = charts.line(orders, x="day", y="orders", point_size=6)
print(big.kind, 'r="6"' in big.svg())
```

```text
line True
```

```python
rows = [
    {"month": "Jan", "region": "North", "sales": 10},
    {"month": "Jan", "region": "South", "sales": 14},
    {"month": "Feb", "region": "North", "sales": 12},
    {"month": "Feb", "region": "South", "sales": 11},
]

chart = charts.bar(
    rows, x="month", y="sales", color="region", stack=True, reference=25
)
print(chart.kind, len(chart.svg()) > 1000)
```

```text
bar True
```

A funnel and small multiples:

```python
steps = [
    {"step": "Visited", "users": 1000},
    {"step": "Signed up", "users": 400},
    {"step": "Paid", "users": 100},
]
funnel = charts.funnel(steps, x="step", y="users", title="Signup funnel")

weekly = [
    {"customer": customer, "week": week, "revenue": revenue}
    for customer, values in {
        "Acme": [10, 12, 9],
        "Birch": [4, 5, 7],
    }.items()
    for week, revenue in enumerate(values, start=1)
]
panels = charts.multiples(weekly, x="week", y="revenue", by="customer")
print(funnel.kind, panels.kind)
```

```text
funnel multiples
```

A chart shows at most 8 series, 2000 points in each series, 200 bars or rows, and 5000 heatmap cells; a funnel shows at most 20 steps and small multiples at most 36 panels (the picture must be big enough for them). A scatter chart shows at most 3 groups. Over a limit the call raises `ChartError`: group or cut the data in the Frame query first. A column of the data that is not a list (a number, a text), a signaling NaN, a `theme` of `svg()` or `png()` that is not a text and `html(export=...)` or `html(zoom=...)` that is not `True` or `False` raise `ChartError` too. With `color=` in a line, area or bar chart, two groups that have one text (`None` and `""`, `1` and `"1"`) raise `ChartError`: they would be one series.

## What you get

| Call | Result |
|---|---|
| `chart.svg()` | a picture as a `str`, with no script. `svg(theme="dark")` for the dark colors |
| `chart.html()` | a `<figure>` with the picture and a table of the numbers, for a web page |
| `chart.png()` | PNG bytes. Needs the extra `charts`. `png(theme="dark", scale=2.0)` |
| `chart.save("revenue.svg")` | writes the file; the end of the name picks `.svg` or `.png`; `save("revenue.png", scale=3.0)` sets the size of a PNG |

In a Jupyter notebook the last line of a cell that holds a chart shows it.

```py
chart.save("revenue.png")
```

`png()` takes `theme="light"` or `theme="dark"` only: `theme="auto"` (which `svg()` accepts) raises `ChartError`, because a PNG has no style sheet to switch.

PNG needs one small package. Without it `png()` raises `ChartExtraError` (a subclass of `ChartError` and of `MissingDependencyError`) and tells you the command:

```text
pip install 'beanie[charts]'
```

PNG files are made with resvg-py (MIT), installed with `pip install 'beanie[charts]'`. `scale` is a number from 0.5 to 4 (2 by default) and the picture may have at most 40 million pixels.

## Two charts on one page

The ids inside a figure come from a hash of its content, so two equal charts get equal ids. When you put two charts inline in one page, pass a different `id` to each: `chart.html(id="revenue")`. The id is letters, digits, hyphen and underscore, starting with a letter. `svg(id=...)` takes it too. `svg(theme="auto")` puts a `<style>` in the picture, written for the id of that picture (`#revenue{...}`), so it does not change other charts of the page: use it for a file or an `<img>`, not inline on a page with a strict `style-src` policy (`html()` needs no inline style).

## On a web page

`html()` returns the figure with the picture as it is. All static assets live in `beanie/charts/static` of the package:

- `beanie-charts.css` and `beanie-charts.js`: hover/focus tooltips, clicking a legend entry to hide/show a series (with automatic axis rescaling), and [zoom](#zoom). The admin panel serves and loads these two files at `/static/charts/` for its query page and notebook charts (each with its own `id`).
- `beanie-charts-export.js`: load this separate script alongside `beanie-charts.js` to unhide and wire the `.bc-tools` **Save SVG** and **Save PNG** buttons.
- `beanie-charts-font.js` (optional, about 100 KB): load with `<script defer src="...">` on pages that have the save buttons if you want exported SVG/PNG files to embed Inter instead of using the page font; the export script never loads it automatically.

The scripts read only the numbers already on the page. Without them the figure is still a valid SVG picture and the table of numbers stays available. Figures added after initial load (for example via an htmx swap) are initialized when you fire `htmx:afterSettle` on `document`; a figure that is already initialized is skipped.

## Themes and palette

Charts use monochrome chrome paired with a high-contrast 8-color categorical palette starting with teal (`#0e7c70` light / `#3fc1b0` dark), blue (`#3a6db5` light / `#6f9bdc` dark), and amber (`#b86e00` light / `#e0a24a` dark). Heatmaps use a 7-step blue ramp.

`beanie-charts.css` exposes `--bc-*` CSS custom properties and switches themes automatically via `prefers-color-scheme: dark` or explicitly with `:root[data-theme="light"]` and `:root[data-theme="dark"]`. You can override individual `--bc-*` tokens in your site stylesheet to match your host theme.

## Zoom

On a page with `beanie-charts.js`, line, area, bar, barh, histogram, scatter and bubble charts can be zoomed (heatmap, funnel and small multiples cannot). Three buttons sit under the chart: Zoom in, Zoom out and Reset zoom (shown only while zoomed).

| Do this | Result |
|---|---|
| Drag on the plot | selects a range and zooms to it. Line, area and bar take the width of the selection; scatter and bubble take the whole rectangle |
| Shift and drag | moves the window |
| Ctrl (or Command) and the wheel | zooms around the pointer. The plain wheel still scrolls the page |
| Double click, `Escape` or `0` | back to the whole chart |
| `+` and `-` | zoom in and out (chart focused) |
| Shift and the arrow keys | move the window by a tenth |
| Two fingers (touch) | pinch to zoom; a one finger vertical drag still scrolls the page |

While the chart is zoomed the value axis follows the points that are inside the window, the labels of the category axis come from those points, and the end labels of the lines are hidden. The size of the dots does not change. Save SVG and Save PNG save the view as you see it; press Reset first to save the whole chart.

```py
chart.html()  # zoom is on
chart.html(
    zoom=False
)  # no zoom and no buttons, for example for one of several charts
```

`zoom` is `True` or `False`; anything else raises `ChartError`. `svg()` and `png()` are pictures and have no zoom.

## Numbers and limits

A number is an `int`, a `float`, a `Decimal` or a BSON `Decimal128` (the type of money in a query result); a bool or a text is an error. Numbers must be between 0.000001 and 1000000000000000 in size (zero and 1e15 itself are fine). A smaller or larger number, and a range that needs more than 6 decimals on the axis, raise `ChartError` with the words "scale the data first": divide the column in the query (for example to thousands) and say so in the title. Zero is always on the axis of bars and areas, also when every number is below zero. A small number is never rounded to zero in a tooltip or a table.

The area of a bubble follows the number in `size` (a bubble is never smaller than a radius of 2 pixels). The heatmap uses seven steps of one color, not a continuous scale. `multiples` draws at most 36 panels, and they need room (see the table above); on a narrow chart there are fewer columns of panels. Listing the same column twice in `y` is an error.

## Names and text

Texts that come from your data (series names, titles, labels) are written as text only. A name like `<script>` shows as the letters `<script>`. Long names are cut: 60 characters for a series, 120 for a title. A missing column is an error that names the column and the columns the data has. A missing number (`None` or NaN) is a gap in a line and no bar in a bar chart.

## Fonts

The picture uses the font Inter for PNG files. It is shipped in the package under the SIL Open Font License; the license text is in `beanie/charts/fonts/Inter-OFL.txt`.
