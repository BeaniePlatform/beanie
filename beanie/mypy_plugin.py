"""The mypy plugin of Beanie: a field read on a document class is
a `FieldRef` of its type, as it is at run time, so `Order.price > 5` and
`ref(Order.price)` are typed in the same way. Switch it on in `mypy.ini` or
`pyproject.toml`:

    [tool.mypy]
    plugins = ["beanie.mypy_plugin"]

A field read on an object keeps the type of the value; what is not a field
(a method, a property, a ClassVar) is left alone.
"""

from collections.abc import Callable

from mypy.nodes import MypyFile, TypeInfo, Var
from mypy.plugin import AttributeContext, Plugin
from mypy.types import Instance, Type

FIELD_REF = "beanie._odm.fields.reference.FieldRef"
DOCUMENT = "beanie.documents.Document"
VIEW = "beanie.documents.View"
MODEL_BASES = frozenset({DOCUMENT, VIEW})


class _BeaniePlugin(Plugin):
    def get_class_attribute_hook(
        self, fullname: str
    ) -> Callable[[AttributeContext], Type] | None:
        # `module.Class.name`: the name may be declared in a parent class,
        # so it is looked up through the class and its bases
        owner, _, name = fullname.rpartition(".")
        if not name or name.startswith("_"):
            return None
        symbol = self.lookup_fully_qualified(owner)
        if symbol is None or not isinstance(symbol.node, TypeInfo):
            return None
        info = symbol.node
        found = info.get(name)
        if (
            found is None
            or not isinstance(found.node, Var)
            or found.node.is_classvar
            or found.node.is_property
            or not any(base.fullname in MODEL_BASES for base in info.mro)
        ):
            return None
        return self._field_reference

    def _field_reference(self, context: AttributeContext) -> Type:
        """`FieldRef[type of the field]`; the field's own type when the
        class of the reference is not in the build."""
        symbol = self.lookup_fully_qualified(FIELD_REF)
        if symbol is None or not isinstance(symbol.node, TypeInfo):
            return context.default_attr_type
        return Instance(symbol.node, [context.default_attr_type])

    def get_additional_deps(
        self, file: MypyFile
    ) -> list[tuple[int, str, int]]:
        """A program that imports Beanie has `FieldRef` in the build, also
        when it never names it."""
        if file.fullname == "beanie":
            return [(10, FIELD_REF.rpartition(".")[0], -1)]
        return []


def plugin(version: str) -> type[Plugin]:
    return _BeaniePlugin


__all__ = [
    "plugin",
]
