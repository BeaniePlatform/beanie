# Native core (beanie-core)

Beanie 3 runs its hot paths in Rust: BSON encoding and decoding, state snapshots and diffs, Decimal128 conversion, and field-path resolution. This code lives in a separate package, `beanie-core`, which Beanie needs. There is no pure-Python fallback: a document encodes in about half the time of the old Python code, and there is only one implementation to keep correct.

## Install

`beanie-core` is installed automatically when you install Beanie:

```shell
pip install --pre "beanie>=3.0.0b1"
```

`beanie-core` is one wheel per platform (Linux, Windows, macOS) and the same wheel works on Python 3.11 to 3.15. Without it, `import beanie` fails at once and says what to install:

```
MissingDependencyError: Beanie needs the native package beanie-core and it is missing: pip install 'beanie-core>=0.9.10,<0.10'
```

`MissingDependencyError` is an `ImportError`, so an `except ImportError` still catches it.

## Versions must match

Beanie and `beanie-core` are released separately but call each other through a fixed interface. Beanie checks the version of the wheel when it is imported. A wheel of another release line stops the import with a message that names both versions:

```
MissingDependencyError: beanie-core 0.5.0 is installed but this Beanie needs beanie-core 0.9.10 (>=0.9.10,<0.10). Install the matching one: pip install -U 'beanie-core>=0.9.10,<0.10'
```

Before 1.0 every minor release of `beanie-core` may change the interface, so Beanie needs the exact minor (0.9.x) and, in it, at least the patch it names (0.9.10): a patch can change the arguments of the calls, so an older core is refused at import. From 1.0 on the major version must be the same and the minor (then the patch) at least the one Beanie asks for. A wheel that is too old to report a version is refused the same way:

```
MissingDependencyError: beanie-core is installed but reports no version, it is too old for this Beanie: pip install -U 'beanie-core>=0.9.10,<0.10'
```

## What the core reads from the driver

To turn a `bson.Decimal128` into bytes, `beanie-core` reads only the public `bson.Decimal128.bid` property (the 16-byte IEEE 754 decimal128 payload). It never reads private PyMongo attributes.

## Build from source

You need a Rust toolchain and `maturin`:

```
pip install maturin
cd rust
maturin develop --release
```

The repository builds the wheels for every platform in `.github/workflows/beanie-core.yml`.
