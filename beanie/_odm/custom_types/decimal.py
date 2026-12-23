import decimal
from typing import Annotated

import pydantic

from beanie._odm.utils.core_loader import load_core

# One call from pydantic straight into native code per value, instead of a
# Python function that calls bson's pure-Python `to_decimal()`.
DecimalAnnotation = Annotated[
    decimal.Decimal,
    pydantic.BeforeValidator(load_core().decimal128_to_decimal),
]
