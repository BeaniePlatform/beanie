"""The mypy plugin `beanie.mypy_plugin`: a field read on the class is a
`FieldRef` of its type, on an object it stays the type of the value, and what
is not a field is left alone. Each case is a small program that mypy checks
with `plugins = ["beanie.mypy_plugin"]`.
Mutation (red): make the plugin return the type unchanged, or `ref()` return
Any, and the cases fail."""

import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.feature

api = pytest.importorskip("mypy.api")

HEADER = """
from decimal import Decimal
from beanie import Document
from beanie.fields import FieldRef, ref


class Order(Document):
    price: Decimal
    tags: list[str] = []
    title: str = ""
    limit: int = 3

    @property
    def total(self) -> int:
        return 1

    def label(self) -> str:
        return self.title
"""


def check(tmp_path: Path, body: str, plugin: bool = True) -> tuple[str, int]:
    source = tmp_path / "case.py"
    source.write_text(HEADER + textwrap.dedent(body))
    config = tmp_path / "mypy.ini"
    config.write_text(
        "[mypy]\n"
        + ("plugins = beanie.mypy_plugin\n" if plugin else "")
        + "cache_dir = "
        + str(tmp_path / ".cache")
        + "\n"
    )
    out, err, code = api.run(
        ["--config-file", str(config), "--no-error-summary", str(source)]
    )
    return out + err, code


def test_a_field_on_the_class_is_a_field_reference(tmp_path: Path) -> None:
    out, code = check(
        tmp_path,
        """
        reveal_type(Order.price)
        reveal_type(Order.tags)
        """,
    )
    assert code == 0, out
    lines = [line for line in out.splitlines() if "Revealed type" in line]
    assert len(lines) == 2, out
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[decimal.Decimal]"'
        in lines[0]
    )
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[builtins.list[builtins.str]]"'
        in lines[1]
        or 'Revealed type is "beanie._odm.fields.reference.FieldRef[list[str]]"'
        in lines[1]
    )


def test_a_comparison_on_the_class_is_typed_on_the_reference(
    tmp_path: Path,
) -> None:
    # a plain Decimal has no `.exists`: only the reference is checked here
    out, code = check(
        tmp_path,
        """
        reveal_type(Order.price.amount)
        """,
    )
    assert code == 0, out
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[Any]"' in out
    )


def test_a_field_on_an_object_keeps_the_type_of_the_value(
    tmp_path: Path,
) -> None:
    out, code = check(
        tmp_path,
        """
        def read(order: Order) -> None:
            reveal_type(order.price)
            reveal_type(order.tags)
        """,
    )
    assert code == 0, out
    lines = [line for line in out.splitlines() if "Revealed type" in line]
    assert len(lines) == 2, out
    assert 'Revealed type is "decimal.Decimal"' in lines[0]
    assert (
        'Revealed type is "builtins.list[builtins.str]"' in lines[1]
        or 'Revealed type is "list[str]"' in lines[1]
    )
    assert "FieldRef" not in out


def test_what_is_not_a_field_is_left_alone(tmp_path: Path) -> None:
    out, code = check(
        tmp_path,
        """
        reveal_type(Order.label)
        reveal_type(Order.total)
        reveal_type(Order.find)
        """,
    )
    assert code == 0, out
    lines = [line for line in out.splitlines() if "Revealed type" in line]
    assert len(lines) == 3, out
    assert 'Revealed type is "def (self: case.Order) -> str"' in lines[0]
    assert 'Revealed type is "def (self: case.Order) -> int"' in lines[1]
    assert 'Revealed type is "Overload(def ' in lines[2]
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[' not in out
    )


INHERITED = """
class BaseOrder(Document):
    created: int = 0
    _secret: int = 0


class ExpressOrder(BaseOrder):
    extra: str = ""
    maybe: int | None = None
"""


def test_a_field_of_a_parent_class_is_a_reference_too(tmp_path: Path) -> None:
    out, code = check(
        tmp_path,
        INHERITED
        + """
reveal_type(ExpressOrder.created)
reveal_type(ExpressOrder.extra)
reveal_type(ExpressOrder.maybe)
reveal_type(Order.id)
""",
    )
    assert code == 0, out
    lines = [line for line in out.splitlines() if "Revealed type" in line]
    assert len(lines) == 4, out
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[builtins.int]"'
        in lines[0]
        or 'Revealed type is "beanie._odm.fields.reference.FieldRef[int]"'
        in lines[0]
    )
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[builtins.str]"'
        in lines[1]
        or 'Revealed type is "beanie._odm.fields.reference.FieldRef[str]"'
        in lines[1]
    )
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[builtins.int | None]"'
        in lines[2]
        or 'Revealed type is "beanie._odm.fields.reference.FieldRef[int | None]"'
        in lines[2]
    )
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[beanie._odm.fields.object_id.BeanieObjectId | None]"'
        in lines[3]
    )


def test_a_name_that_starts_with_an_underscore_is_not_a_field(
    tmp_path: Path,
) -> None:
    out, code = check(
        tmp_path, INHERITED + "\nreveal_type(BaseOrder._secret)\n"
    )
    assert code == 0, out
    lines = [line for line in out.splitlines() if "Revealed type" in line]
    assert len(lines) == 1, out
    assert (
        'Revealed type is "builtins.int"' in lines[0]
        or 'Revealed type is "int"' in lines[0]
    )
    assert "FieldRef" not in out


def test_ref_of_a_field_is_not_wrapped_twice_with_the_plugin(
    tmp_path: Path,
) -> None:
    out, code = check(tmp_path, "reveal_type(ref(Order.price))\n")
    assert code == 0, out
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[decimal.Decimal]"'
        in out
    )
    assert "FieldRef[beanie" not in out
    assert "FieldRef[FieldRef" not in out


def test_ref_gives_the_reference_without_the_plugin(tmp_path: Path) -> None:
    out, code = check(
        tmp_path,
        """
        reveal_type(ref(Order.price))
        """,
        plugin=False,
    )
    assert code == 0, out
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[decimal.Decimal]"'
        in out
    )


def test_without_the_plugin_a_class_field_is_still_its_type(
    tmp_path: Path,
) -> None:
    out, code = check(tmp_path, "reveal_type(Order.price)\n", plugin=False)
    assert code == 0, out
    assert 'Revealed type is "decimal.Decimal"' in out


def test_a_field_reference_is_not_a_value(tmp_path: Path) -> None:
    out, code = check(
        tmp_path,
        """
        def total(order: Order) -> Decimal:
            return Order.price
        """,
    )
    assert code != 0, out
    assert "Incompatible return value type" in out
    assert 'got "FieldRef[Decimal]"' in out


def test_a_view_field_on_the_class_is_a_field_reference(
    tmp_path: Path,
) -> None:
    out, code = check(
        tmp_path,
        """
        from beanie import View

        class CheapProduct(View):
            price: Decimal
            title: str

            def summary(self) -> str:
                return self.title

        reveal_type(CheapProduct.price)
        reveal_type(CheapProduct.title)
        reveal_type(CheapProduct.summary)
        query = CheapProduct.find(CheapProduct.price > Decimal(400))

        def read(row: CheapProduct) -> None:
            reveal_type(row.price)
        """,
    )
    assert code == 0, out
    lines = [line for line in out.splitlines() if "Revealed type" in line]
    assert len(lines) == 4, out
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[decimal.Decimal]"'
        in lines[0]
    )
    assert (
        'Revealed type is "beanie._odm.fields.reference.FieldRef[builtins.str]"'
        in lines[1]
        or 'Revealed type is "beanie._odm.fields.reference.FieldRef[str]"'
        in lines[1]
    )
    assert (
        'Revealed type is "def (self: case.CheapProduct) -> str"' in lines[2]
    )
    assert 'Revealed type is "decimal.Decimal"' in lines[3]
