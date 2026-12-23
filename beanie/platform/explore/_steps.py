"""
The names of the steps of Frame that code may call, taken from Frame itself.

Every method of Frame that is a step carries the mark `is_pipeline_step`
(the `_step` decorator of the pipeline builder), so a new step is in the
code reader's language as soon as it is written: a new `@_step` method is
exposed to the code language BY DEFAULT, and NOT_STEPS is the opt-out. Only
the steps that code may NOT call are named here; the code reader and the
vocabulary read STEPS.
"""

from __future__ import annotations

from beanie._odm.queries.frame import Frame

# raw_stage is never allowed (new steps are added to Frame instead); explain
# runs the pipeline; clear_sort, head and tail change or repeat what the
# pipeline already says and are not part of a saved query.
NOT_STEPS = frozenset({"raw_stage", "explain", "clear_sort", "head", "tail"})

STEPS = (
    frozenset(
        name
        for name in dir(Frame)
        if not name.startswith("_")
        and getattr(getattr(Frame, name), "is_pipeline_step", False)
    )
    - NOT_STEPS
)
