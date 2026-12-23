"""Plain mixin classes, not `Protocol`s or `abc.ABC` subclasses - some
declare `@abstractmethod` stubs purely as documentation of a contract
the mixing class must satisfy, with nothing enforcing it at runtime
(see `tests/odm/test_interfaces_mro.py`).

Two families, named for what they're mixed into:

- `*ModelInterface` - shared behavior for `Document`/`View`
  (e.g. `FindModelInterface`, `StateModelInterface`).
- `*QueryInterface` - shared behavior for the `Query` classes in
  `beanie._odm.queries` (e.g. `UpdateQueryInterface`, `SessionQueryInterface`).
"""
