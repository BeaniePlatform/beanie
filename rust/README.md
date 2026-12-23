# beanie-core

`beanie-core` is the Rust/PyO3 native core for Beanie v3. It handles BSON document encoding, strict state diffing, and `bson.Decimal128` conversion.

It is installed automatically as a required dependency when you install Beanie v3:

```shell
pip install --pre "beanie>=3.0.0b1"
```

## Requirements

- **Python 3.11+** (built as an `abi3` wheel)
- `pymongo` (for `bson.Decimal128` values)

`beanie-core` reads only public, documented Pydantic attributes (`model_fields`, attribute access, `model_extra`) and the type table passed in by Beanie. It never invokes Pydantic serializers or touches Pydantic's internal core schema.

## Links

- Website: https://beanie.one
- Documentation: https://docs.beanie.one
- Source code: https://github.com/BeaniePlatform/beanie

## Build and test from source

```shell
pip install maturin
cd rust
maturin develop --release
cargo fmt --check && cargo clippy --release -- -D warnings
```

The version in `rust/Cargo.toml` and `rust/pyproject.toml` must match `CORE_REQUIRES` in Beanie.

## License

`beanie-core` is source-available under the [Business Source License 1.1](https://github.com/BeaniePlatform/beanie/blob/main/LICENSE) (BSL 1.1), issued by Beanie Platform LLC. Third-party Rust crates retain their respective licenses (see `THIRD-PARTY-NOTICES.txt` in the wheel/sdist and [NOTICE](https://github.com/BeaniePlatform/beanie/blob/main/NOTICE)). The `LICENSE` accompanying each release governs.

- Non-production use is free for everyone.
- Production use is free for organizations that, including their affiliates, have **both** less than USD 10,000,000 in annual gross revenue and fewer than 250 employees and contractors combined.
- Organizations meeting or exceeding either threshold require a commercial license for production use while BSL applies, unless separately authorized (contact `licensing@beanie.one` or visit `beanie.one`).
- Each version transitions to `GPL-2.0-or-later` on the Change Date specified in its accompanying `LICENSE` (`2029-12-22` for this version) or the fourth anniversary of its first public distribution under BSL 1.1, whichever comes first.
