"""The path of Beanie 2 `beanie.odm.union_doc`: the class was removed, so
reading `UnionDoc` from here raises the error that says what to use instead."""

from beanie._moved import old_names

__getattr__ = old_names("beanie.odm.union_doc")
