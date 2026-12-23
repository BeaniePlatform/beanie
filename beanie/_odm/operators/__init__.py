from abc import abstractmethod
from collections.abc import Iterator, Mapping
from copy import copy
from typing import Any, Self

from beanie.exceptions import UsageError


class BaseOperator(Mapping[str, Any]):
    """
    Base operator.
    """

    @property
    @abstractmethod
    def query(self) -> Mapping[str, Any]:
        """The MongoDB expression this operator stands for."""

    def _hold(self, **fields: Any) -> None:
        """Put the fields of the operator in place. Only `__init__` calls it:
        an operator is not changed after it is made."""
        for name, value in fields.items():
            object.__setattr__(self, name, value)

    def __setattr__(self, name: str, value: Any) -> None:
        raise UsageError(
            f"operators cannot be changed after creation: {type(self).__name__}"
            f" has no settable '{name}'",
            hint="Build a new operator with the value you want.",
        )

    def __getitem__(self, item: str) -> Any:
        return self.query[item]

    def __iter__(self) -> Iterator[str]:
        return iter(self.query)

    def __len__(self) -> int:
        return len(self.query)

    def __repr__(self) -> str:
        return repr(self.query)

    def __str__(self) -> str:
        return str(self.query)

    def copy(self) -> Self:
        return copy(self)
