"""
The login of the operator for the direct notebook.

The operator gives the RUNNER one connection string (an environment variable,
never a file). This module reads it, says what the relay and the cell get from
it, and judges what the login may do. The connection string is a secret: no
message, no repr and no log line of this module holds the password.

What goes where:
- the hosts and the TLS options go to the relay (`relay_target`): the relay
  opens the connection, checks the certificate and presents the client
  certificate, so the cell never sees any of them;
- the user, the password, the authentication database and the mechanism go to
  the cell inside a connection string that points at the socket of ITS session
  (`client_uri`): the driver talks plain bytes over the socket, the relay
  carries them to the member.

The container connects to one member at a time (`directConnection=true`,
`readPreference=secondaryPreferred`): the driver cannot discover the members of
a replica set from inside a container with no network. A target with several
hosts is a list the relay tries in turn.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from pymongo import AsyncMongoClient
from pymongo.errors import (
    ConfigurationError,
    OperationFailure,
    PyMongoError,
    ServerSelectionTimeoutError,
)
from pymongo.uri_parser import parse_uri

from beanie.exceptions import ContainerError
from beanie.notebook._container.relay import Target
from beanie.notebook._kernel.scrub import MASK

DEFAULT_TIMEOUT_MS = 60_000
APP_NAME = "beanie-notebook"
MECHANISMS = (None, "DEFAULT", "SCRAM-SHA-1", "SCRAM-SHA-256", "MONGODB-X509")

# What the built-in `read` role holds next to the collections of its database:
# three old read-only system collections. Any other system collection, and the
# admin database, are refused.
READ_ROLE_SYSTEM = frozenset(
    {"system.js", "system.indexes", "system.namespaces"}
)

# The actions of the built-in `read` role (as a mongo:8 server lists them).
# ONLY these are allowed: a login with any other action is refused, so a role
# that can stop the server, kill operations or run `applyOps` cannot pass
# because its action was not on a list of bad ones.
READ_ACTIONS = frozenset(
    {
        "changeStream",
        "collStats",
        "dbHash",
        "dbStats",
        "find",
        "killCursors",
        "listCollections",
        "listIndexes",
        "listSearchIndexes",
        "planCacheRead",
        "performRawDataOperations",
    }
)

# Databases a notebook login never gets, whatever the actions: the admin
# database, the oplog and startup log of `local` (every write of every
# database, with the old values) and the internal `config` database.
SYSTEM_DATABASES = frozenset({"admin", "local", "config"})

# Actions that change data or settings: only used to word the refusal.
WRITE_ACTIONS = frozenset(
    {
        "insert",
        "update",
        "remove",
        "createCollection",
        "createIndex",
        "dropCollection",
        "dropDatabase",
        "dropIndex",
        "renameCollectionSameDB",
        "collMod",
        "convertToCapped",
        "createUser",
        "dropUser",
        "grantRole",
        "revokeRole",
        "anyAction",
    }
)

REFUSED_OPTIONS = {
    "tlsInsecure": "the relay checks the certificate of the database",
    "tlsAllowInvalidHostnames": "the relay checks the name in the certificate "
    "(it asks for the host name of the target)",
    "tlsAllowInvalidCertificates": "the relay checks the certificate of the "
    "database",
    "tlsCertificateKeyFilePassword": "a client key with a password cannot be "
    "read by the relay",
}

SUPPORTED_OPTIONS = (
    "authMechanism",
    "authSource",
    "directConnection",
    "replicaSet",
    "ssl",
    "timeoutMS",
    "tls",
    "tlsCAFile",
    "tlsCertificateKeyFile",
)
_SUPPORTED_LOWER = frozenset(name.lower() for name in SUPPORTED_OPTIONS)
_URI_CREDENTIALS_RE = re.compile(
    r"mongodb(?:\+srv)?://[^\s/@]+@", re.IGNORECASE
)


@dataclass(frozen=True)
class Login:
    """What a connection string says, with the password kept out of every
    printed form."""

    hosts: tuple[tuple[str, int], ...]
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    database: str | None = None
    auth_source: str | None = None
    mechanism: str | None = None
    tls: bool = False
    tls_ca: str | None = None
    tls_client_pem: str | None = None
    timeout_ms: int = DEFAULT_TIMEOUT_MS
    notes: tuple[str, ...] = ()


def _problem(text: str, hint: str | None = None) -> ContainerError:
    return ContainerError(text, "login", hint=hint)


def _scrub_uri_error(uri: str, text: str) -> str:
    """Redact URI and userinfo credentials from a parser error without
    corrupting unrelated English words that happen to match the password."""
    cleaned = text.replace(uri, MASK)
    cleaned = _URI_CREDENTIALS_RE.sub(MASK, cleaned)
    netloc = uri.split("://", 1)[-1].split("/", 1)[0].split("?", 1)[0]
    userinfo, at, _ = netloc.rpartition("@")
    if at and userinfo:
        cleaned = cleaned.replace(f"{userinfo}@", MASK)
    return cleaned


def _tls_file_problem() -> ContainerError:
    return _problem(
        "the TLS file in the connection string cannot be read",
        hint="Check the path and permissions of the TLS certificate and CA files.",
    )


def parse_login(
    uri: str, parse: Callable[..., dict[str, Any]] = parse_uri
) -> Login:
    """Read the connection string of the operator. Refuses, in words, what the
    relay cannot carry."""
    if not isinstance(uri, str) or not uri.strip():
        raise _problem(
            "the connection string of the notebook login is empty",
            "Give a mongodb:// or mongodb+srv:// string in the environment "
            "variable.",
        )
    if not uri.startswith(("mongodb://", "mongodb+srv://")):
        raise _problem(
            "the connection string of the notebook login must start with "
            "mongodb:// or mongodb+srv://",
            hint="Write the address as mongodb://host:27017/db or mongodb+srv://host/db.",
        )
    try:
        parsed = parse(uri, warn=False)
    except OSError:
        raise _tls_file_problem() from None
    except (PyMongoError, ValueError) as error:
        # `from None` on purpose: the text of the driver may name a part of the string, the
        # password, so the driver error must not stay in the traceback or
        # the log. The text of the new error is scrubbed of the password.
        raise _problem(
            "the connection string of the notebook login cannot be read: "
            + _scrub_uri_error(uri, str(error)),
            hint="Check the characters of the address; a password with special characters must be percent-encoded.",
        ) from None
    # the driver gives some option names in camel case and some in lower
    # case: read them all in lower case
    raw_options = parsed.get("options") or {}
    options = {str(key).lower(): value for key, value in raw_options.items()}
    for name, reason in REFUSED_OPTIONS.items():
        if options.get(name.lower()):
            raise _problem(
                f"the option {name} cannot be used: {reason}",
                "Remove it from the connection string.",
            )
    mechanism = options.get("authmechanism")
    if mechanism not in MECHANISMS:
        raise _problem(
            f"the authentication mechanism {mechanism} cannot be used",
            "Use a user with a password (SCRAM) or a client certificate "
            "(MONGODB-X509).",
        )
    if mechanism == "DEFAULT":
        mechanism = None
    username = parsed.get("username") or None
    if username is None and mechanism != "MONGODB-X509":
        raise _problem(
            "the connection string has no login (no user name)",
            "Give a database user that has the read role only.",
        )
    for raw_key in raw_options:
        key_name = str(raw_key)
        if key_name.lower() not in _SUPPORTED_LOWER:
            raise _problem(
                f"the option {key_name} cannot be used: the notebook relay does not support it",
                hint=(
                    f"Remove {key_name} from the connection string. "
                    f"Supported options: {', '.join(SUPPORTED_OPTIONS)}."
                ),
            )
    hosts = tuple((str(h), int(p)) for h, p in parsed["nodelist"])
    tls = bool(options.get("tls") or options.get("ssl"))
    if mechanism == "MONGODB-X509":
        if not tls:
            raise _problem(
                "the authentication mechanism MONGODB-X509 requires tls=true",
                hint="Add tls=true and tlsCertificateKeyFile=/path/to/client.pem to the connection string.",
            )
        if not options.get("tlscertificatekeyfile"):
            raise _problem(
                "the authentication mechanism MONGODB-X509 requires tlsCertificateKeyFile",
                hint="Add tlsCertificateKeyFile=/path/to/client.pem to the connection string.",
            )
    notes: list[str] = []
    if len(hosts) > 1 or options.get("replicaset"):
        notes.append(
            "The notebook connects to one member at a time, through the "
            "relay: the hosts are tried in turn and a cell reads from the one "
            "that answers."
        )
        notes.append(
            "The container cannot discover the members of a replica set, so "
            "the cell is told directConnection=true and "
            "readPreference=secondaryPreferred; to move to another member, "
            "change the list of hosts (or the DNS name) and restart the "
            "runner."
        )
    if "timeoutms" in options:
        raw_timeout = options["timeoutms"]
        if raw_timeout is None or float(raw_timeout) <= 0:
            raise _problem(
                "the option timeoutMS must be above zero",
                hint="Give a timeoutMS above zero in milliseconds, or remove it from the connection string.",
            )
        timeout_ms = round(float(raw_timeout) * 1000)
    else:
        timeout_ms = DEFAULT_TIMEOUT_MS
    return Login(
        hosts=hosts,
        username=username,
        password=parsed.get("password"),
        database=parsed.get("database") or None,
        auth_source=options.get("authsource") or None,
        mechanism=mechanism,
        tls=tls,
        tls_ca=options.get("tlscafile") or None,
        tls_client_pem=options.get("tlscertificatekeyfile") or None,
        timeout_ms=timeout_ms,
        notes=tuple(notes),
    )


def relay_target(login: Login) -> Target:
    """Where the relay sends the bytes, and how it opens the connection."""
    return Target(
        login.hosts,
        tls=login.tls,
        tls_ca=login.tls_ca,
        tls_client_pem=login.tls_client_pem,
        server_name=None,  # every host asks for its own name
    )


def client_uri(login: Login, session_id: str, socket_path: str) -> str:
    """The connection string a session's cell uses: its socket, the login, no
    TLS option (the relay owns the TLS), one member, the session as the name
    of the application (a hint for the operator's own log, not evidence)."""
    userinfo = ""
    if login.username is not None:
        userinfo = (
            f"{quote(login.username, safe='')}:"
            f"{quote(login.password or '', safe='')}@"
        )
    query = [
        "directConnection=true",
        "readPreference=secondaryPreferred",
        f"appName={APP_NAME}:{session_id}",
        f"timeoutMS={login.timeout_ms}",
    ]
    if login.auth_source:
        query.append(f"authSource={quote(login.auth_source, safe='')}")
    if login.mechanism:
        query.append(f"authMechanism={login.mechanism}")
    path = f"/{quote(login.database, safe='')}" if login.database else "/"
    return (
        f"mongodb://{userinfo}{quote(socket_path, safe='')}{path}"
        f"?{'&'.join(query)}"
    )


def login_problem(reply: Any) -> str | None:
    """
    What is wrong with a notebook login, from the reply of `connectionStatus`
    with privileges; None when it can only read. A notebook login may read,
    and may not write, change indexes or users, reach every resource, read
    system collections (the three old read-only ones of the `read` role
    excepted) or touch the admin database.
    """
    info = reply.get("authInfo") if isinstance(reply, dict) else None
    if not isinstance(info, dict) or not info.get("authenticatedUsers"):
        return (
            "the notebook login is not authenticated: use a database user "
            "with the read role only"
        )
    privileges = info.get("authenticatedUserPrivileges")
    if not isinstance(privileges, list) or not privileges:
        # a server that does not say what the login may do is not a yes
        return (
            "the server did not list any privileges of the notebook login, "
            "so it cannot be shown that it only reads: give it the read "
            "role of one database"
        )
    for entry in privileges:
        problem = _privilege_problem(entry)
        if problem is not None:
            return problem
    return None


def _privilege_problem(entry: Any) -> str | None:
    """What is wrong with one privilege of the login, or None. Both lists are
    white lists: the resource must be a named user database (or a collection
    of one) and the actions must be the ones of the read role."""
    if not isinstance(entry, dict):
        return (
            "the notebook login has a privilege the check cannot read: give "
            "it the read role of one database only"
        )
    resource = entry.get("resource")
    resource = resource if isinstance(resource, dict) else {}
    actions: set[str] = {str(a) for a in entry.get("actions") or ()}
    if resource.get("anyResource"):
        return "the notebook login may reach every resource"
    if resource.get("cluster"):
        return (
            "the notebook login has rights on the whole cluster: "
            f"{', '.join(sorted(actions)) or 'some actions'}; give it the "
            "read role of one database only"
        )
    database = resource.get("db")
    collection = str(resource.get("collection", ""))
    where = ".".join(
        part
        for part in (database, collection)
        if isinstance(part, str) and part
    )
    writes = sorted(actions & WRITE_ACTIONS)
    if not isinstance(database, str) or not database:
        if writes:
            return _write_problem(writes, where)
        return (
            "the notebook login has a right that is not on one named "
            "database (it reaches every database): give it the read role "
            "of one database only"
        )
    if database in SYSTEM_DATABASES:
        return (
            f"the notebook login has rights on the {database} database "
            "(the admin, local and config databases are not for a notebook): "
            "give it the read role of one user database only"
        )
    if collection.startswith("system.") and (
        collection not in READ_ROLE_SYSTEM
    ):
        return f"the notebook login may read a system collection ({where})"
    if writes:
        return _write_problem(writes, where)
    extra = sorted(actions - READ_ACTIONS)
    if extra:
        return (
            "the notebook login has actions that the read role does not "
            f"have: {', '.join(extra)} on {where or 'a resource'}; give "
            "it the read role only (a server that gave the read role a "
            "new action needs this list changed)"
        )
    return None


def _write_problem(writes: list[str], where: str) -> str:
    return (
        "the notebook login may change data or settings: "
        f"{', '.join(writes)} on {where or 'a resource'}; give it the "
        "read role only"
    )


async def check_login(
    uri: str, client_cls: Callable[..., Any] = AsyncMongoClient
) -> str | None:
    """Ask the server what the notebook login may do: None when it can only
    read, else the reason. A server that cannot be asked is a reason too."""
    client: Any = None
    try:
        client = client_cls(uri, serverSelectionTimeoutMS=5000)
        reply = await client.admin.command(
            {"connectionStatus": 1, "showPrivileges": True}
        )
        return login_problem(reply)
    except OSError:
        raise _tls_file_problem() from None
    except OperationFailure as error:
        if error.code == 18:
            return (
                "the rights of the notebook login could not be checked: "
                "authentication failed (wrong user name, password, or authSource)"
            )
        suffix = f" (code {error.code})" if error.code is not None else ""
        return (
            "the rights of the notebook login could not be checked: "
            f"the server refused connectionStatus{suffix}"
        )
    except ServerSelectionTimeoutError as error:
        lowered = str(error).lower()
        if any(word in lowered for word in ("ssl", "tls", "certificate")):
            return (
                "the rights of the notebook login could not be checked: "
                "TLS handshake or certificate check failed"
            )
        return (
            "the rights of the notebook login could not be checked: the "
            "server did not answer"
        )
    except ConfigurationError:
        return (
            "the rights of the notebook login could not be checked: "
            "invalid connection or TLS configuration (ConfigurationError)"
        )
    except PyMongoError as error:
        return (
            "the rights of the notebook login could not be checked: "
            f"{type(error).__name__}"
        )
    finally:
        if client is not None:
            await client.close()
