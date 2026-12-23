"""
The fixed profile of a notebook container (design note, section 4).

`build_spec` makes the profile from the runner's own code; a request only
brings the session, the image key's image and the limits. `check_spec` is the
self check of the final arguments, made before the engine call: it follows the
OWASP Docker Security Cheat Sheet and refuses a container that breaks a rule,
whatever built it.
"""

from __future__ import annotations

import hashlib
import hmac
import posixpath
import re

from pydantic import BaseModel, ConfigDict, Field

from beanie.exceptions import ContainerError
from beanie.notebook._container.limits import (
    DEFAULTS,
    Limits,
    ResolvedLimits,
)
from beanie.notebook._container.relay import SESSION_ID
from beanie.notebook._container.seccomp import strict_profile

USER = "10001:10001"
# where the one socket file of the relay appears inside the container
RELAY_SOCKET = "/run/db/m.sock"
LOG_MAX_SIZE = "10m"
RUNTIMES = (None, "runsc")
ALLOWED_ENV = ("PYTHONUTF8", "BEANIE_NOTEBOOK_SESSION")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
USER_RE = re.compile(r"^[1-9][0-9]*:[1-9][0-9]*$")
TMPFS_SIZE_RE = re.compile(r"^size=([1-9][0-9]*)[kmgKMG]?$")
MB = 1024 * 1024
SHM_BYTES = 16 * MB  # /dev/shm of a container
MAX_SHM_BYTES = 16 * MB


class ContainerSpec(BaseModel):
    """Everything the engine is told about one container."""

    model_config = ConfigDict(frozen=True)

    name: str
    image: str
    labels: dict[str, str]
    command: tuple[str, ...] = ()  # the image entry point is the supervisor
    user: str = USER
    network: str = "none"
    cap_drop: tuple[str, ...] = ("ALL",)
    cap_add: tuple[str, ...] = ()
    security_opt: tuple[str, ...] = ("no-new-privileges",)
    # the text of the seccomp profile (JSON): the strict one of the runner
    seccomp: str = ""
    read_only: bool = True
    tmpfs: tuple[tuple[str, str], ...] = ()
    # /dev/shm is a writable memory file system that the engine adds to
    # every container: it is kept small and checked like the others
    shm_bytes: int = 0
    mounts: tuple[tuple[str, str], ...] = ()
    # the host path of the session's relay socket (direct notebook): the
    # ONLY thing of the host a container may see, mounted read only
    relay_socket: str | None = None
    devices: tuple[str, ...] = ()
    ipc: str = "private"
    pid: str = "private"
    init: bool = False  # the supervisor is PID 1: an init would share its pipe
    privileged: bool = False
    memory_bytes: int = 0
    memory_swap_bytes: int = 0
    pids_limit: int = 0
    cpus: float = 0.0
    nofile: int = 1024
    log_max_size: str = LOG_MAX_SIZE
    runtime: str | None = None
    stop_timeout: int = 5
    env: dict[str, str] = Field(default_factory=dict)


def _need(value: float | None) -> float:
    if value is None:  # cannot happen: `over(DEFAULTS)` fills every field
        raise ContainerError(
            "a limit is missing",
            "profile",
            hint="Give every limit of the profile a value.",
        )
    return value


def person_label(person: str, key: str = "") -> str:
    """A short keyed hash of the person for the labels: the name stays
    private, and cannot be guessed from the label without the key."""
    return hmac.new(key.encode(), person.encode(), hashlib.sha256).hexdigest()[
        :16
    ]


def build_spec(
    *,
    session: str,
    person: str,
    runner_id: str,
    image: str,
    limits: Limits | ResolvedLimits,
    runtime: str | None = None,
    label_key: str = "",
    relay_socket: str | None = None,
) -> ContainerSpec:
    """The profile of one container. `limits` is already capped."""
    if runtime not in RUNTIMES:
        raise ContainerError(
            f"the runtime {runtime!r} is not allowed",
            "profile",
            hint="Leave it out, or use runsc (gVisor).",
        )
    got = (
        limits if isinstance(limits, ResolvedLimits) else limits.over(DEFAULTS)
    )
    work, tmp = _need(got.work_mb), _need(got.tmp_mb)
    pids, cpus = _need(got.pids), _need(got.cpus)
    memory = int(_need(got.memory_mb) * MB)
    tmpfs = "rw,noexec,nosuid,nodev,size=%dm,uid=10001,gid=10001,mode=%s"
    return ContainerSpec(
        name=f"nb-{session}",
        image=image,
        labels={
            "beanie.notebook": "1",
            "beanie.runner": runner_id,
            "beanie.person": person_label(person, label_key),
            "beanie.session": session,
        },
        shm_bytes=SHM_BYTES,
        seccomp=strict_profile(),
        tmpfs=(
            ("/work", tmpfs % (work, "0700")),
            ("/tmp", tmpfs % (tmp, "1777")),
        ),
        memory_bytes=memory,
        memory_swap_bytes=memory,
        pids_limit=int(pids),
        cpus=float(cpus),
        runtime=runtime,
        relay_socket=relay_socket,
        env={"PYTHONUTF8": "1", "BEANIE_NOTEBOOK_SESSION": session},
    )


def _socket_problem(
    spec: ContainerSpec, relay_directory: str | None
) -> str | None:
    """Why the relay socket of the spec is not the one this runner makes."""
    path = spec.relay_socket or ""
    session = spec.labels.get("beanie.session", "")
    if relay_directory is None:
        return "the runner has no relay, so no socket may be mounted"
    if not SESSION_ID.fullmatch(session):
        return (
            f"the session {session!r} is not valid for a socket in "
            "the relay folder"
        )
    expected = posixpath.join(relay_directory, f"{session}.sock")
    if path != expected or posixpath.normpath(path) != path:
        return (
            f"the socket must be {expected!r}, the socket of this session "
            "in the relay folder"
        )
    return None


def _confinement_problems(spec: ContainerSpec) -> list[str]:
    problems: list[str] = []
    if spec.privileged:
        problems.append("the container is privileged")
    if spec.network != "none":
        problems.append(f"the network must be none, it is {spec.network!r}")
    if spec.cap_add or spec.cap_drop != ("ALL",):
        problems.append("capabilities: all must be dropped and none added")
    if "no-new-privileges" not in spec.security_opt:
        problems.append("no-new-privileges is missing")
    for option in spec.security_opt:
        lowered = option.lower().replace(" ", "")
        if lowered.startswith("seccomp=unconfined"):
            problems.append("seccomp is unconfined")
        if lowered.startswith("apparmor=unconfined"):
            problems.append("apparmor is unconfined")
        if lowered.startswith("label=disable") or lowered == "label:disable":
            problems.append("label confinement (SELinux) is disabled")
    if spec.seccomp != strict_profile():
        problems.append(
            "seccomp: the profile must be the strict one of the runner"
        )
    if not spec.read_only:
        problems.append("the root file system must be read only")
    return problems


def _isolation_problems(
    spec: ContainerSpec, relay_directory: str | None
) -> list[str]:
    problems: list[str] = []
    if not USER_RE.match(spec.user) or spec.user != USER:
        problems.append(f"the user must be {USER}, it is {spec.user!r}")
    for option in spec.security_opt:
        if option != "no-new-privileges":
            problems.append(f"the security option {option!r} is not allowed")
    if spec.command:
        problems.append(
            "the command must be empty: the entry point is the supervisor"
        )
    if spec.nofile <= 0:
        problems.append("the file limit (ulimit) must be above zero")
    if spec.mounts:
        problems.append("a mount of the host is not allowed")
    if spec.relay_socket is not None:
        wanted = _socket_problem(spec, relay_directory)
        if wanted:
            problems.append(wanted)
    if spec.devices:
        problems.append("a device of the host is not allowed")
    if spec.ipc != "private":
        problems.append("ipc must be private")
    if spec.init:
        problems.append(
            "an init process holds the pipe of the container (/proc/1/fd/1)"
        )
    if spec.pid != "private":
        problems.append("pid must be private")
    return problems


def _limit_problems(spec: ContainerSpec) -> list[str]:
    problems: list[str] = []
    if spec.memory_bytes <= 0:
        problems.append("the memory limit is missing")
    if spec.memory_swap_bytes != spec.memory_bytes:
        problems.append("swap must equal memory (no swap)")
    if spec.pids_limit <= 0:
        problems.append("the pids limit is missing")
    if spec.cpus <= 0:
        problems.append("the cpu limit is missing")
    if not spec.log_max_size:
        problems.append("the log size limit is missing")
    if spec.runtime not in RUNTIMES:
        problems.append(f"the runtime {spec.runtime!r} is not allowed")
    if not 0 < spec.shm_bytes <= MAX_SHM_BYTES:
        problems.append(
            "the shared memory (/dev/shm) must be set and at most "
            f"{MAX_SHM_BYTES // MB} MB"
        )
    if spec.stop_timeout <= 0:
        problems.append("the stop timeout must be above zero")
    return problems


def _content_problems(spec: ContainerSpec, require_digest: bool) -> list[str]:
    problems: list[str] = []
    if sorted(path for path, _ in spec.tmpfs) != ["/tmp", "/work"]:
        problems.append("tmpfs must be exactly /work and /tmp")
    for path, options in spec.tmpfs:
        words = options.split(",")
        missing = [w for w in ("noexec", "nosuid", "nodev") if w not in words]
        if missing or not any(TMPFS_SIZE_RE.fullmatch(w) for w in words):
            problems.append(
                f"tmpfs {path} needs noexec, nosuid, nodev and a positive size"
            )
    if require_digest and not DIGEST.search(spec.image):
        problems.append("the image is not pinned by digest (name@sha256:...)")
    for key, value in spec.env.items():
        if key not in ALLOWED_ENV or "mongodb" in value.lower():
            problems.append(f"the environment variable {key} is not allowed")
    return problems


def check_spec(
    spec: ContainerSpec,
    *,
    require_digest: bool,
    relay_directory: str | None = None,
) -> None:
    """Refuse a container that breaks a rule; the error lists every problem.
    `relay_directory` is the folder of the runner's relay sockets: a socket
    is accepted only as `<folder>/<session>.sock`, the session's own."""
    problems = [
        *_confinement_problems(spec),
        *_isolation_problems(spec, relay_directory),
        *_limit_problems(spec),
        *_content_problems(spec, require_digest),
    ]
    if problems:
        raise ContainerError(
            "the container profile breaks the rules: " + "; ".join(problems),
            "profile",
            hint="This is a bug in the runner, not in your settings.",
        )
