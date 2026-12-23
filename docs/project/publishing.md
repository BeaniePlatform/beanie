# Publishing a version

Only the project owner, `roman-right`, publishes Beanie. A merged pull request or a push to `main` never publishes a package. The owner starts the release by hand.

This page describes the steps.

## One-time setup

These settings live outside the repository:

1. Keep `main` protected. Do not give release rights to other users.
2. Create two GitHub environments, `pypi` (for **Publish project**) and `release` (for **beanie-core release**). Configure both environments with:
   - required reviewer set to `roman-right`,
   - deployment branches restricted to `main` only.
3. In the Trusted Publisher settings of the `beanie` project on PyPI, set:
   - owner `BeaniePlatform`,
   - repository `beanie`,
   - workflow file `github-actions-publish-project.yml`,
   - environment `pypi`.

With a Trusted Publisher no PyPI password or token is stored in GitHub.

## Prepare the release

1. Open a release pull request that changes two things:
   - the version in `beanie/__init__.py`, in `__version__`. This is the only place of the version. `pyproject.toml` reads it from there.
   - the changelog in `docs/project/changelog.md`, with a new entry at the top. The script `scripts/generate_changelog.py` helps to collect the merged pull requests since the last tag.
2. Wait for the tests of the pull request. One of the jobs, `verify-package`, builds the package and checks that its version matches `__version__`.
3. Merge the pull request into `main`.

## Tag the release

On the merged commit, create an annotated tag with the exact version as its name, and push it:

```shell
git tag -a 3.0.0 -m "Release 3.0.0"
git push origin 3.0.0
```

A lightweight tag is rejected by the next step. Use `-a`.

## Publish to PyPI

1. Open the **Publish project** workflow in GitHub Actions.
2. Choose **Run workflow**, run it from `main`, and enter the name of the tag, for example `3.0.0`.

The workflow only runs for the user `roman-right`. Before it publishes, it checks:

- the tag is an annotated tag and points to the commit that is checked out,
- that commit is part of the history of `main`,
- the version in the built package is the same as the tag,
- `scripts/check_publish_leaks.py` passes on the built wheel, sdist, images, and docs (and on `rust/dist/*.whl` in **beanie-core release**) before signing and uploading.

Before the upload, the job `sbom` makes the software bill of materials (SBOM, CycloneDX JSON) of the release, from the tag. The upload waits for it: a release without its SBOMs cannot go out. There is one SBOM for each group of extras of `beanie` (`sbom-python-core`, `sbom-python-admin`, ...) and one for the Rust crates inside `beanie-core` (`sbom-beanie-core`). Each file is checked by `scripts/check_sbom.py`: CycloneDX format, the version of Beanie as the root, every package with a name, a version and a package url, and the required packages present. The files carry no path of the build machine.

Then it builds the package with `flit` and uploads it to PyPI through the Trusted Publisher.

## Create the GitHub release

After the upload succeeds, create a release on GitHub from the same tag. Copy the text of the changelog entry into it. Download the `sbom-*` artifacts of the **Publish project** run and attach them to the release, so a company that reviews the package finds the lists next to it. The same run signs the files (build provenance and the SBOM of the wheel) and PyPI keeps the attestation of the upload; how a user checks them is on the page [Verifying a release](verifying.md).

## Documentation

The documentation is published by the **Publish docs** workflow when `main` changes. It builds the site with `python scripts/build_docs.py`, as described in [Developing Beanie](development.md).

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

`beanie-core` has its own release workflow, **beanie-core release**, started by hand by the owner for an annotated tag. It builds a wheel for each platform and the source package, signs them (build provenance, and the SBOM of the Rust crates for each wheel) and keeps the files as artifacts of the run. It does not publish: the way `beanie-core` reaches its users is decided apart from it.
