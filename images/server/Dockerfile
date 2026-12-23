# Images of the Beanie admin panel and the Beanie MCP server (#744).
#
# One file, two targets: `admin` and `mcp`.
#
#   python images/server/build.py admin --core-wheel <beanie-core linux wheel>
#   python images/server/build.py mcp --core-wheel <beanie-core linux wheel>
#
# What is in an image: Python slim, the libraries of admin.lock or mcp.lock
# (versions and hashes, wheels only), and the wheels of beanie and beanie-core
# that build.py puts into wheels/. Nothing else: no shell tools, no compiler,
# no package manager, no secret, no database. The process runs as the user
# 10001 and needs a read only root file system (run it with --read-only and a
# tmpfs on /tmp, see compose.example.yaml). It makes no outgoing connection but
# the one to your database and, in server mode, the login providers you set up.
#
# The base image is pinned by digest, the same one as the notebook kernel
# image. To move it, pull the new tag, copy its digest here and in
# images/notebook-kernel/Dockerfile and rerun the tests.
ARG PYTHON_IMAGE=python:3.14-slim-trixie@sha256:22eafb370920ad8b429e0aec3fff433e0669968519f5d60469d83729c138b28b

FROM ${PYTHON_IMAGE} AS build-admin
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
COPY admin.lock /tmp/requirements.lock
COPY wheels/ /tmp/wheels/
# Every package must be in the lock file with its hash, and only as a wheel:
# nothing is built here, so no compiler is needed. Beanie itself comes from
# the wheels that were built from this checkout, without an index.
RUN /opt/venv/bin/python -m pip install --require-hashes --only-binary :all: \
        --no-deps -r /tmp/requirements.lock \
 && /opt/venv/bin/python -m pip install --no-index --no-deps /tmp/wheels/*.whl \
 && /opt/venv/bin/python -m pip uninstall -y pip \
 && rm -rf /opt/venv/share /opt/venv/include

FROM ${PYTHON_IMAGE} AS build-mcp
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
COPY mcp.lock /tmp/requirements.lock
COPY wheels/ /tmp/wheels/
RUN /opt/venv/bin/python -m pip install --require-hashes --only-binary :all: \
        --no-deps -r /tmp/requirements.lock \
 && /opt/venv/bin/python -m pip install --no-index --no-deps /tmp/wheels/*.whl \
 && /opt/venv/bin/python -m pip uninstall -y pip \
 && rm -rf /opt/venv/share /opt/venv/include

FROM ${PYTHON_IMAGE} AS base
ARG BEANIE_VERSION=unknown
ENV PYTHONUTF8=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin
# The base image has no use for pip here: nothing is installed at run time.
# Setuid and setgid bits are taken off everything; the user is not root.
RUN /usr/local/bin/python -m pip uninstall -y pip setuptools wheel 2>/dev/null || true; \
    rm -rf /root/.cache; \
    find / -xdev -type f \( -perm -4000 -o -perm -2000 \) -exec chmod a-s {} + ; \
    /usr/sbin/groupadd --gid 10001 beanie \
 && /usr/sbin/useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin beanie \
 && mkdir /app && chown 10001:10001 /app
WORKDIR /app
ENTRYPOINT ["beanie"]

FROM base AS admin
ARG BEANIE_VERSION=unknown
LABEL org.opencontainers.image.title="beanie-admin" \
      org.opencontainers.image.description="The Beanie admin panel in server mode" \
      org.opencontainers.image.licenses="BUSL-1.1" \
      org.opencontainers.image.version="${BEANIE_VERSION}"
COPY --from=build-admin /opt/venv /opt/venv
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-I", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/health', timeout=2)"]
CMD ["admin", "--run", "server", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]

FROM base AS mcp
ARG BEANIE_VERSION=unknown
LABEL org.opencontainers.image.title="beanie-mcp" \
      org.opencontainers.image.description="The Beanie MCP server in server mode" \
      org.opencontainers.image.licenses="BUSL-1.1" \
      org.opencontainers.image.version="${BEANIE_VERSION}"
COPY --from=build-mcp /opt/venv /opt/venv
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-I", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8765/health', timeout=2)"]
CMD ["mcp", "--run", "server", "--transport", "http", "--host", "0.0.0.0", "--port", "8765", "--proxy-headers"]
