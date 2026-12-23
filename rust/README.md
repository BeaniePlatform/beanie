# beanie-core

The native core of Beanie: document encoding, the strict comparison of
states and the Decimal128 conversion. Beanie needs it (there is no
other implementation) and checks its version at import.

What it reads: `model_fields`, attribute access, `model_extra` and the type
table Beanie passes in. It never runs pydantic serializers and never touches
pydantic's core schema, so it depends only on public, documented behaviour.

What it needs: Python 3.11+ (abi3 wheel) and pymongo (it builds
`bson.Decimal128` values).

## Versions

The version in `Cargo.toml` and `pyproject.toml` must be the same (tested in tests/ci/test_core_release.py). Beanie checks it at import against `CORE_REQUIRES` in `beanie/odm/utils/core_loader.py`: when the version changes (the minor or the patch), change both. User docs: docs/odm/native-core.md.

## Build and test

```
pip install maturin
cd rust
maturin develop --release        # into the active environment
cargo fmt --check && cargo clippy --release -- -D warnings
pytest tests/odm/test_encoder_native.py   # from the repository root
```

The tests of the encoder check it against expected values and against
pymongo's `bson` (tests/odm/test_native_oracles.py).
