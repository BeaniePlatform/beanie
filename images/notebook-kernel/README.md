# `beanie-notebook` container image

The image the runner starts for a notebook in `container` mode: Python slim,
the scientific libraries (matplotlib, numpy, pandas, polars), and Beanie
(`beanie` + `beanie-core`). The kernel supervisor (`beanie.notebook._kernel.supervisor`)
runs as PID 1 and speaks JSON-RPC 2.0 over stdin/stdout with the runner,
carrying `beanie.__version__` in its `ready` handshake.

| File | What it is |
|---|---|
| `Dockerfile` | two stages; base image pinned by digest; installs only from the lock file (with hashes, wheels only) and local `beanie` + `beanie-core` wheels; user 10001 |
| `requirements.in` | the fixed list of libraries |
| `requirements.lock` | the full closure with sha256 hashes, for amd64 and arm64 |
| `build.py` | builds the `beanie` wheel from this checkout and copies `--core-wheel`, then builds `beanie-notebook`; needs `pip install build` |

Change a library: edit `requirements.in`, then

    uv pip compile images/notebook-kernel/requirements.in --universal --generate-hashes \
      --python-version 3.14 --only-binary :all: --no-header --no-annotate \
      -o images/notebook-kernel/requirements.lock

Move the base image: `docker pull python:3.14-slim-trixie`, copy the digest from
`docker image inspect` into `ARG PYTHON_IMAGE` in the Dockerfile.

CI: `.github/workflows/notebook-image.yml` (build, checks, Trivy scan, every Monday too).
