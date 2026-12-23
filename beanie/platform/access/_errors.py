from pydantic import ValidationError

from beanie._odm.utils.error_text import validation_line

MAX_PROBLEMS = 5


def validation_error_text(error: ValidationError) -> str:
    """
    What the model refused in a document, field by field, safe to show to a
    client: the place and pydantic's own message of each problem, never the
    value that was refused (a value may be a secret).
    """
    problems = error.errors()
    shown = "; ".join(
        validation_line(item) for item in problems[:MAX_PROBLEMS]
    )
    more = len(problems) - MAX_PROBLEMS
    return (
        f"the model of the collection refused the document ({shown}"
        + (f"; and {more} more" if more > 0 else "")
        + ")"
    )
