"""
Typing check for the field parameters of Frame. Run by `pyright` and `mypy`;
nothing executes.

At run time `Order.customer_id` is a field object, for the checker it is an
`int`, so a Frame method must take a field of any type.
"""

from datetime import datetime

from pydantic import BaseModel

from beanie import Document, agg
from beanie.fields import PydanticObjectId


class AddressPart(BaseModel):
    city: str


class Customer(Document):
    code: int
    name: str


class Order(Document):
    customer_id: int
    supplier_id: PydanticObjectId | None = None
    placed: datetime
    total: float
    address: AddressPart
    tags: list[str] = []


def check_fields_of_any_type() -> None:
    frame = Order.find().frame()
    frame.join(Customer, left_on=Order.customer_id, right_on=Customer.code)
    frame.join(Customer, left_on=Order.supplier_id)
    frame.lookup(Customer, left_on=Order.customer_id, right_on=Customer.code)
    frame.group_by(Order.customer_id, Order.address.city).agg(
        total_sum=agg.Sum(Order.total)
    )
    frame.group_by(day=Order.placed)
    frame.sort(Order.total)
    frame.sort(-Order.total, Order.customer_id)
    frame.select(Order.customer_id, Order.total)
    frame.select(total=Order.total)
    frame.drop(Order.total)
    frame.drop_nulls(Order.supplier_id)
    frame.unique(Order.customer_id)
    frame.top(Order.customer_id)
    frame.time_bucket(Order.placed, "day", by=(Order.customer_id,))
    frame.explode(Order.tags)
    frame.pivot(index=Order.customer_id, on=Order.address.city)
    frame.unpivot(on=[Order.total], index=[Order.customer_id])
    frame.describe(Order.total)
    frame.bucket(Order.total, boundaries=[0, 10])
    frame.with_columns(
        running=agg.Sum(Order.total).over(
            partition_by=Order.customer_id, sort=Order.placed
        )
    )
