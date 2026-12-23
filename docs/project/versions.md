# Versions and compatibility

Beanie 3 follows semantic versioning (`major.minor.patch`). This page says what the version number promises and what it does not.

!!! note "Release lines and licenses"
    Beanie maintains two branches: **`main`** carries Beanie 3 (licensed under BSL 1.1), and **`v2`** carries Beanie 2 (licensed under Apache-2.0). See [Licensing](licensing.md) for the full terms.

## What 3.x promises

- **Names.** A public name keeps working in every 3.x release. A public name is a name in `__all__` of a public module (a module whose dotted path has no part that starts with an underscore); a public module without `__all__` has as public names the classes and functions defined in it.
- **Signatures.** The signature of a public function, class or method is part of the promise: the names and the order of its parameters, which of them are keyword-only, its defaults, and whether it is `async`. Adding an optional parameter or a new method is allowed in a minor release. Anything else that is not compatible needs a major release.
- **Behavior.** What the documentation says a call does stays the same inside 3.x. A bug fix that makes a call do what the documentation says is not a break.

## What 3.x does not promise

- A name that starts with an underscore, and everything in a module whose path has a part that starts with an underscore (`beanie._odm`, `beanie.platform.access._service`).
- A member of a class that starts with an underscore.
- The words of an error message.

## Stability levels

Every public module has one of three levels; the import paths do not change with the level. The old paths of Beanie 2, that is `beanie.odm` with its sub-modules and `beanie.migrations.controllers` with its sub-modules, are outside the levels: they are aliases that warn (see [Deprecated in 3.0](deprecated.md)), and their only promise is the term for deprecations below. One of them, `beanie.odm.union_doc`, only says what replaced a removed class.

| Level | Promise | Modules |
|---|---|---|
| `stable` | Full promise: names, signatures, behavior, and the deprecation term below. | Core ODM (`beanie`, `beanie.documents`, `beanie.fields`, `beanie.queries` with Frame, `beanie.operators`, `beanie.agg`, `beanie.actions`, `beanie.bulk`, `beanie.database`, `beanie.settings`, `beanie.search`, `beanie.sync`, `beanie.exceptions`), `beanie.auth`, `beanie.cache`, `beanie.compat`, `beanie.embedding_worker`, `beanie.fastapi`, `beanie.graphql`, `beanie.migrations`, `beanie.mypy_plugin`, `beanie.platform.access`, and the command line. |
| `experimental` | May change in a minor release with a line in the [changelog](changelog.md); removal needs only a short warning. | The admin panel, `beanie.platform.introspection`, `beanie.platform.mcp`, `beanie.platform.explore`, `beanie.queue`, `beanie.charts`, `beanie.notebook`, `beanie.testing`, and `beanie.web`. |
| `internal` | No stability promise. | `beanie._odm` and every path with a leading underscore. |

Every public function and method on a `stable` name exposes only types exported by `stable` modules in its signature.

## How a deprecated name is removed

A name that Beanie wants to remove first gives a `DeprecationWarning` that names the new place (see [Deprecated in 3.0](deprecated.md)). It is removed in an ordinary minor release, but not earlier than **three releases and three months** after the first release that warns, whichever is later. The warning does not name the version of the removal.

The Beanie 2 names that moved are on the page [Migrating from 2.x](migrating-from-2x.md).

## Reading the changelog

- A heading with `(BREAKING)` marks a change that makes code written for an earlier release behave differently or stop working. In a 3.x release it is only a change that the promise above allows: the removal of a deprecated name after its term, or a bug fix that makes a call do what the documentation says. Anything else that is not compatible waits for the next major release.
- A name that is deprecated is listed on [Deprecated in 3.0](deprecated.md); the warning names the new place, and the term above starts with the first release that warns.
