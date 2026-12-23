# Publishing a version

Only the project owner, `roman-right`, publishes Beanie. A merged pull request or a push to `main` never publishes a package. The owner starts the release by hand.

This page describes the steps.

## One-time setup

These settings live outside the repository:

1. Keep `main` protected. Do not give release rights to other users.
2. Create two GitHub environments, `pypi` (for **Publish project**) and `release` (for **beanie-core release**). Configure both environments with:
   - required reviewer set to `roman-right`,
   - deployment branches restricted to `main` only.
3. In the Trusted Publisher settings on PyPI, configure both packages:
   - **`beanie-core`**: owner `BeaniePlatform`, repository `beanie`, workflow file `beanie-core-release.yml`, environment `pypi`.
   - **`beanie`**: owner `BeaniePlatform`, repository `beanie`, workflow file `github-actions-publish-project.yml`, environment `pypi`.

With a Trusted Publisher no PyPI password or token is stored in GitHub.

## Prepare the release

1. Open a release pull request that changes two things:
   - the version in `beanie/__init__.py`, in `__version__`. This is the only place of the version. `pyproject.toml` reads it from there.
   - the changelog in `docs/project/changelog.md`, with a new entry at the top. The script `scripts/generate_changelog.py` helps to collect the merged pull requests since the last tag.
2. Wait for the tests of the pull request. One of the jobs, `verify-package`, builds the package and checks that its version matches `__version__`.
3. Merge the pull request into `main`.

## Tag the release

On the merged commit, create an annotated tag with the exact version as its name, and push it (for example, `beanie-core-0.9.9` for the native core or `3.0.0b1` for Beanie):

```shell
git tag -a 3.0.0b1 -m "Release 3.0.0b1"
git push origin 3.0.0b1
```

A lightweight tag is rejected by the next step. Use `-a`.

## Publication sequence

Because `beanie` depends on `beanie-core`, publish in this order:

1. Publish **`beanie-core`** first via **beanie-core release** (for example, tag `beanie-core-0.9.9`).
2. Confirm `beanie-core` is available on PyPI and that `beanie/pyproject.toml` declares the matching `beanie-core` runtime dependency.
3. Verify clean installation of the built `beanie` wheel in a fresh environment outside the repository (`pip install`, `import beanie`, `import beanie_core`, `pip check`).
4. Publish **`beanie`** via **Publish project** (for example, tag `3.0.0b1`).

## Publish to PyPI

1. Open the **Publish project** workflow in GitHub Actions.
2. Choose **Run workflow**, run it from `main`, and enter the name of the tag, for example `3.0.0b1`.

The workflow only runs for the user `roman-right` from `main`. Before it publishes, it runs two mandatory compliance gates against the exact tag:

- **`sbom`**: generates CycloneDX JSON SBOMs for every group of extras (`sbom-python-core`, `sbom-python-admin`, ...) and `beanie-core`, verified by `scripts/check_sbom.py`.
- **`licenses` (`release: true`)**: runs strict release-mode dependency license scanning across all extras and policy files.

The publish job waits for both `sbom` and `licenses` (`needs: [sbom, licenses]`), and then checks:

- the tag is an annotated tag and points to the commit that is checked out,
- that commit is part of the history of `main`,
- the version in the built package is the same as the tag,
- `scripts/check_publish_leaks.py` passes on the built wheel, sdist, images, and docs before signing and uploading.

Then it builds the package with `flit`, signs build provenance and SBOM attestations, and uploads it to PyPI through the Trusted Publisher (`environment: pypi`).

## Create the GitHub release

After the upload succeeds, create a release on GitHub from the same tag. Copy the text of the changelog entry into it. Download the `sbom-*` artifacts of the **Publish project** run and attach them to the release, so a company that reviews the package finds the lists next to it. The same run signs the files (build provenance and the SBOM of the wheel) and PyPI keeps the attestation of the upload; how a user checks them is on the page [Verifying a release](verifying.md).

## Documentation

Documentation is built locally with `python scripts/build_docs.py` (see [Developing Beanie](development.md)) and hosted separately at `https://docs.beanie.one`. Pushes to `main` do not automatically deploy documentation.

## The SBOM by hand

The workflow **SBOM** can be run on its own (**Run workflow**), and it runs on a pull request that changes `pyproject.toml`, the Rust lock file or the scripts. Locally, in an environment that holds only Beanie and what to describe:

```shell
pip install cyclonedx-bom maturin
python -m venv target && target/bin/pip install ./rust .
(cd rust && maturin build --release --out dist)
python scripts/make_sbom.py --python target/bin/python -o sbom.cdx.json
python scripts/make_sbom.py --rust-wheel rust/dist/beanie_core-*.whl -o sbom-core.cdx.json
```

## The native package

`beanie-core` has its own manual release workflow, **beanie-core release** (`.github/workflows/beanie-core-release.yml`), started by hand by `roman-right` from `main` for an annotated tag (for example, `beanie-core-0.9.9`).

1. It runs mandatory **`sbom`** and **`rust_licenses`** gates on the exact tag (reconciling `rust/Cargo.lock` against `rust/THIRD-PARTY-NOTICES.txt`, verifying `rust/LICENSE` sync, and checking `rust/pyproject.toml` `license-files`).
2. The `build` job (`environment: release`) builds platform wheels (`ubuntu-latest`, `windows-latest`, `macos-latest`) and the Rust sdist (`ubuntu-latest`), verifies `Cargo.lock` reconciliation with `rust/THIRD-PARTY-NOTICES.txt`, checks required license files in both wheels and sdist, runs `scripts/check_publish_leaks.py`, and signs build provenance and SBOM attestations.
3. The `publish` job (`environment: pypi`) downloads the signed artifacts and uploads them to PyPI via Trusted Publishing (`attestations: true`).
