# Docker images for the admin panel and the MCP server

Two small images run `beanie admin` and `beanie mcp` in server mode: one for the [admin panel](admin-server.md), one for the [MCP server](mcp.md). You build them from the sources of Beanie. Nothing is published to a registry: you build the image, scan it, sign it and push it to your own registry.

What is in an image: Python slim (pinned by digest), the libraries of a lock file (every version and hash is fixed, wheels only), and Beanie. What is not in it: a shell tool for the network, a compiler, a package manager, a database or a secret.

!!! note "Container notebook kernel image"
    The repository also ships a third image under `images/notebook-kernel/` (`beanie-notebook`) for isolated container notebooks. See [the notebook image](admin-notebook-container.md#the-image) and [the notebook with your own image](admin-notebook-image.md).

## Build

Build once per target. You need Docker, the package `build` (`pip install build`), and the Linux wheel of `beanie-core` for the CPU of the image (the core release builds them):

```shell
python images/server/build.py admin --core-wheel dist/beanie_core-<version>-cp311-abi3-manylinux_2_28_x86_64.whl --tag registry.example.com/beanie-admin:3
python images/server/build.py mcp   --core-wheel dist/beanie_core-<version>-cp311-abi3-manylinux_2_28_x86_64.whl --tag registry.example.com/beanie-mcp:3
```

The script builds the wheel of `beanie` from your checkout, puts the `beanie` and `beanie-core` wheels in `images/server/wheels/` (never committed) and runs `docker build --target admin` or `--target mcp`. The build needs the package index once, to fetch the locked wheels, and checks every hash. A package that is not in the lock, or a file with another hash, stops the build. The finished image never needs the network for itself.

The locks `admin.lock` and `mcp.lock` are rewritten with `python images/server/lock.py` (needs `uv` and the network). The admin image has the panel with login (`admin`, `auth-starlette`, `auth-jwt`, `auth-oauth`); the MCP image has `mcp` and `auth-jwt`. The notebook (it needs the Docker socket), the assistant (it calls an AI provider) and the vector extras are not in an image.

## Run

Both images start the server mode on every address of the container, so a port is open only where you publish it. The image has the connection string neither in an environment variable nor in a file: give it as a secret file.

```shell
docker run --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -v ./secrets/mongo_uri:/run/secrets/mongo_uri:ro \
  -v ./beanie.toml:/config/beanie.toml:ro \
  -e BEANIE_SECRET \
  -p 127.0.0.1:8080:8080 \
  beanie-admin:3 admin --run server --host 0.0.0.0 --port 8080 \
    --connection-string-file /run/secrets/mongo_uri --config /config/beanie.toml
```

- `--read-only --tmpfs /tmp`: read-only root filesystem with an in-memory `/tmp` (the only writable path needed).
- `--cap-drop ALL --security-opt no-new-privileges:true`: drop all Linux capabilities and block privilege escalation; runs as non-root `USER 10001`.
- `-e BEANIE_SECRET`: pass `BEANIE_SECRET` (>= 32 chars) from your secret store; never bake it into the image or config file.

- The panel refuses to start with no user. Make the first one once, with the same image and the same database: `docker run --rm -it ... beanie-admin:3 admin --connection-string-file /run/secrets/mongo_uri user create root --role admin --password` (add the same `-v` and `-e BEANIE_SECRET` options as above; `-it` is needed because `--password` asks for the password on the terminal).
- The process runs as the user `10001`. The root file system can be read only; the one place that must be writable is `/tmp`, in memory.
- The admin panel refuses plain HTTP on a network address. Say in `beanie.toml` that a proxy ends TLS (`proxy_headers = true` in `[server]`, with `forwarded_allow_ips`), or give a certificate. A working starting file is `images/server/admin.example.toml`. If you set `allow_hosts`, keep `127.0.0.1` in it: the health check of the image asks the panel on that name, and any other name gets the answer 421.
- `BEANIE_SECRET` (at least 32 characters) is the secret of the panel. Pass it from your secret store, never write it in the image or in a file.
- The MCP image listens on `8765`. Every client has a token tied to a user; see [MCP server](mcp.md).
- `/health` answers on both images. The image has a `HEALTHCHECK` that asks it from inside.

## Compose example with MongoDB

`images/server/compose.example.yaml` starts MongoDB, the admin panel and the MCP server. The database is on a network that has no way out and no published port. The two Beanie services have a read only root, no capabilities, no new privileges, and publish their port on `127.0.0.1` only:

```shell
cd images/server
mkdir secrets
printf 'mongodb://beanie:CHANGE_ME@mongo:27017/app?authSource=admin' > secrets/mongo_uri
printf 'CHANGE_ME' > secrets/mongo_password
export BEANIE_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
docker compose -f compose.example.yaml up
```

Both services stop at start with "there are no users yet" until the first user exists. Make it once, with the command of the first list above (`docker run --rm -it ... user create root --role admin --password`), as soon as MongoDB runs; the services start again by themselves.

It is an example to copy. Put a proxy with TLS in front, pin the MongoDB image by digest, and change the passwords.

## Your own models

The images have no `pip`, so nothing is installed at run time. To show your models (`--models myapp.models`), make an image of your own on top, with the code of your models and only the libraries they need:

```dockerfile
FROM registry.example.com/beanie-admin:3
COPY --chown=10001:10001 myapp /app/myapp
```

A library that your models need and that is not in the lock must be added in a build stage of your own, as the `Dockerfile` of `images/server` does it (locked, with hashes, wheels only).
