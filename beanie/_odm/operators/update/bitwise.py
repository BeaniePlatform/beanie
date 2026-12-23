from abc import ABC
from collections.abc import Mapping
from typing import Any

from beanie._odm.operators.update import BaseUpdateOperator


class BaseUpdateBitwiseOperator(BaseUpdateOperator, ABC): ...


class Bit(BaseUpdateBitwiseOperator):
    """
    `$bit` update query operator

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/update/bit/>
    """

    expression: Mapping[Any, Any]

    def __init__(self, expression: Mapping[Any, Any]) -> None:
        self._hold(expression=expression)

    @property
    def query(self) -> dict[str, Any]:
        return {"$bit": self.expression}
