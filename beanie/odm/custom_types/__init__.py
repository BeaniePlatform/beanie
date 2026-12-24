"""The path of Beanie 2 `beanie.odm.custom_types`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._moved import old_names

__getattr__ = old_names("beanie.odm.custom_types")
