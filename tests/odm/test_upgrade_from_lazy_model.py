"""What a user of 2.2 keeps after the parser moved into Beanie."""

import pickle

from mypy import api

from tests.odm.models import Sample

USER_CODE = """
from pydantic import Field

from beanie import Document


class Product(Document):
    name: str
    price: int = Field(1, alias="price_db")


def use(product: Product) -> None:
    Product(name="a", price=1, unknown=2)
    product.not_declared = 1
    product.something_else
    Product.something_else
"""


async def test_a_document_pickled_by_2_2_equals_a_new_one(preset_documents):
    fresh = await Sample.find_one()
    state = fresh.__getstate__()
    # 2.2 saved this private attribute of lazy-model's base class
    state["__pydantic_private__"] = {
        **state["__pydantic_private__"],
        "_lazily_parsed": False,
    }
    old = Sample.__new__(Sample)
    old.__setstate__(state)

    assert pickle.loads(pickle.dumps(old)) == fresh


def test_mypy_reports_nothing_new_on_a_document(tmp_path):
    source = tmp_path / "user_code.py"
    source.write_text(USER_CODE)

    out, err, status = api.run(
        [
            str(source),
            "--follow-imports=silent",
            "--cache-dir",
            str(tmp_path / "cache"),
        ]
    )

    assert (status, err) == (0, ""), out
