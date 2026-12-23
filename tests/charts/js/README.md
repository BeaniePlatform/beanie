# Script tests of the charts

`beanie/charts/static/beanie-charts.js` (tooltip, legend, axis, keyboard) and `beanie-charts-export.js` (picture export) add behavior to the static chart markup of `beanie.charts` (spec version 1).

- `script.test.js` and `types.test.js`: behavior in jsdom, against markup built by `fixture.js` and `fixture2.js` (stacked, barh, scatter, heatmap, funnel, multiples).the way the Python side writes it. Includes hostile labels and specs.
- `static.test.js`: the checks of the Lawyer (comment on #481: A1 to A5, B, V) as greps over the script text, and the size budget (core at most 18 KB minified and 7 KB gzipped, raised for the zoom in #503 (it was 12 and 4.5 KB by decision 126), export at most 3 KB and 1.5 KB).
- `browser.test.js`: the same scripts in Edge or Chrome of the machine, served under a strict policy (`script-src 'self'`, `img-src 'self' data:`, `connect-src 'none'`), with real SVG and PNG downloads. Skips without a browser.
- `harness.js`: jsdom page with recording stubs for layout, animation frames, object URLs and canvas.

    cd tests/charts/js
    npm ci                 (once; the CI job does this too)
    cd ../../..
    python -m pytest tests/charts/test_script_js.py

Coverage (c8, 95 percent for lines, branches and functions) is checked by the pytest test.

Commands for the CI job (Agent 5 owns the workflow): `npm ci --prefix tests/charts/js`, then `BEANIE_REQUIRE_JSDOM=1 pytest --no-cov tests/charts/test_script_js.py` (the real-browser tests skip when no Edge or Chrome is found; set `BEANIE_BROWSER` to a path, or `BEANIE_REQUIRE_BROWSER=1` to make a missing browser a failure).
