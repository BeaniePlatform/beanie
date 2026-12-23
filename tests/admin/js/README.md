# Script tests of the panel

`inline_test.js`, `inline_list_test.js`, `delete_window_test.js`, and `role_form_modes_test.js` drive `beanie/platform/admin/static/inline.js` and `beanie/platform/admin/static/admin.js` in jsdom against real pages of the panel. `tests/admin/test_inline_js.py` runs them inside pytest and skips them when Node or jsdom is missing.

    cd tests/admin/js
    npm ci                 (once; the CI job does this too)
    cd ../../..
    python -m pytest tests/admin/test_inline_js.py

Every check prints `ok` or `FAIL`; a run ends with `ALL OK` when nothing failed.
