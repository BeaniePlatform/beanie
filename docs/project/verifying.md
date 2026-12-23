# Verifying a release

A company that installs Beanie can check where the files came from before it trusts them. Every release file is signed by the build that made it. The signature says: this file was built by this workflow, from this commit of this repository, and nobody changed it afterwards. It does not say the code is free of bugs. For that, read the code and the lists below.

## What is signed

| File | What is signed | Where it comes from |
|---|---|---|
| the wheel and the source package of `beanie` | build provenance | the workflow **Publish project** |
| the wheels and the source package of `beanie-core` | build provenance | the workflow **beanie-core release** |
| every SBOM (`sbom-python-*.cdx.json`, `sbom-beanie-core.cdx.json`) | build provenance | the same workflows |
| the wheel of `beanie` | its SBOM (the core install) | the workflow **Publish project** |
| the wheels of `beanie-core` | the SBOM of the Rust crates | the workflow **beanie-core release** |
| the files uploaded to PyPI | PEP 740 attestations of the Trusted Publisher | the upload step of **Publish project** |

The signatures are GitHub artifact attestations. They work for files that were built by GitHub Actions of the repository, whatever place the files are downloaded from. The commands below verify releases from `BeaniePlatform/beanie` (replace with your fork's `OWNER/REPO` if verifying a fork).

## Check a file

With the [GitHub CLI](https://cli.github.com/):

```shell
gh attestation verify beanie-3.0.0-py3-none-any.whl --repo BeaniePlatform/beanie
```

The command checks the signature and prints the workflow and the commit that built the file. It fails when the file was changed, or built somewhere else.

Check the SBOM that belongs to a wheel:

```shell
gh attestation verify beanie-3.0.0-py3-none-any.whl --repo BeaniePlatform/beanie \
    --predicate-type https://cyclonedx.org/bom
```

Check a file that came from PyPI, with the attestation that PyPI keeps for it:

```shell
pip install pypi-attestations
pypi-attestations verify pypi --repository https://github.com/BeaniePlatform/beanie \
    pypi:beanie-3.0.0-py3-none-any.whl
```

## Read the lists

The SBOM of a release is a CycloneDX file (JSON). It lists every package that comes with Beanie and with each group of extras, with the version and the package url of each. Feed it to the tool your company uses for the review of dependencies. The same packages are checked for known vulnerabilities every week by the **Audit** workflow, and the packages that Beanie itself calls out to are listed in `tests/ci/network_allow_list.json`.

## For the project owner

How a release is made and where the files are kept: [Publishing a version](publishing.md).
