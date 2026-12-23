from abc import abstractmethod
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.bulk import BulkWriter
from beanie._odm.fields import FieldRef
from beanie._odm.operators.update.general import (
    CurrentDate,
    Inc,
    Set,
)


class UpdateQueryInterface:
    """
    Update methods
    """

    @abstractmethod
    def update(
        self,
        *args: Mapping[str, Any],
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **kwargs: Any,
    ):
        return self

    def set(
        self,
        expression: dict[FieldRef | str | Any, Any],
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,
    ):
        """
        Set the given fields to the given values.

        This is the method form of the [Set](operators/update.md#set) operator.

            await Product.find(Product.sku == "A-1").set({Product.stock: 40})

        :param expression: a mapping from field to the new value
        :param session: the client session to run the update in
        :param bulk_writer: hand the operation to a BulkWriter, which will
            run it later
        :param pymongo_kwargs: extra keyword arguments for the update call
        :return: the pending update (a chainable query object)
        """
        return self.update(
            Set(expression),
            session=session,
            bulk_writer=bulk_writer,
            **pymongo_kwargs,
        )

    def current_date(
        self,
        expression: dict[datetime | FieldRef | str, Any],
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,
    ):
        """
        Stamp the given fields with the present date and time.

        This is the method form of the CurrentDate operator.

            await Product.find(Product.sku == "A-1").current_date(
                {Product.checked_at: True}
            )

        :param expression: a mapping from field to the way the time is stored
        :param session: the client session to run the update in
        :param bulk_writer: hand the operation to a BulkWriter, which will
            run it later
        :param pymongo_kwargs: extra keyword arguments for the update call
        :return: the pending update (a chainable query object)
        """
        return self.update(
            CurrentDate(expression),
            session=session,
            bulk_writer=bulk_writer,
            **pymongo_kwargs,
        )

    def inc(
        self,
        expression: dict[FieldRef | float | int | str, Any],
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,
    ):
        """
        Add a number to the given fields; a negative number subtracts.

        This is the method form of the Inc operator.

            await Product.find(Product.sku == "A-1").inc({Product.stock: -2})

        :param expression: a mapping from field to the number to add
        :param session: the client session to run the update in
        :param bulk_writer: hand the operation to a BulkWriter, which will
            run it later
        :param pymongo_kwargs: extra keyword arguments for the update call
        :return: the pending update (a chainable query object)
        """
        return self.update(
            Inc(expression),
            session=session,
            bulk_writer=bulk_writer,
            **pymongo_kwargs,
        )
