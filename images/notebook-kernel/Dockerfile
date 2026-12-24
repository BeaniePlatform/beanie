# Notebook container image (`beanie-notebook`).
#
# What it is: Python slim, the fixed list of scientific libraries
# (`requirements.in` / `requirements.lock` with hashes), and Beanie +
# beanie-core installed from local wheels in `wheels/`. No secret, no network
# tool, no compiler. The runner starts it with the fixed hard profile
# (read-only root, no network, uid 10001).
#
# Build: images/notebook-kernel/build.py (builds the beanie wheel and copies
# `--core-wheel` into `wheels/`). The base image is pinned by digest.
ARG PYTHON_IMAGE=python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

FROM ${PYTHON_IMAGE} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
COPY requirements.lock /tmp/requirements.lock
COPY wheels/ /tmp/wheels/
# Every package must be in the lock file with its hash, and only as a wheel:
# nothing is built here, so no compiler is needed.
RUN /opt/venv/bin/python -m pip install --require-hashes --only-binary :all: \
        --no-deps -r /tmp/requirements.lock \
 && /opt/venv/bin/python -m pip install --no-index --no-deps /tmp/wheels/*.whl \
 && /opt/venv/bin/python -m pip uninstall -y pip \
 && rm -rf /opt/venv/share /opt/venv/include

FROM ${PYTHON_IMAGE}
ARG BEANIE_VERSION=unknown
LABEL org.opencontainers.image.title="beanie-notebook" \
      org.opencontainers.image.description="Beanie notebook container image" \
      org.opencontainers.image.licenses="BUSL-1.1" \
      org.opencontainers.image.version="${BEANIE_VERSION}"
ENV PYTHONUTF8=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib \
    PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin
COPY --from=build /opt/venv /opt/venv
# The base image has no pip of its own use here: nothing is installed at run
# time (and the container has no network). Setuid and setgid bits are taken
# off everything; the user is not root and cannot use them anyway.
RUN /usr/local/bin/python -m pip uninstall -y pip setuptools wheel 2>/dev/null || true; \
    rm -rf /root/.cache; \
    find / -xdev -type f \( -perm -4000 -o -perm -2000 \) -exec chmod a-s {} + ; \
    /usr/sbin/groupadd --gid 10001 kernel \
 && /usr/sbin/useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin kernel \
 && mkdir /work && chown 10001:10001 /work
USER 10001:10001
WORKDIR /work
# The supervisor (PID 1) of the kernel lives in `beanie.notebook._kernel`. The
# runner gives no command: the arguments of the supervisor have defaults.
ENTRYPOINT ["python", "-I", "-m", "beanie.notebook._kernel.supervisor"]
