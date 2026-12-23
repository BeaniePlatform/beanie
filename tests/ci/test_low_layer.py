"""BEANI-1861 slice F: the core of the rights is a low layer.

The modules that answer "what does a role hold" (`Grants`, the rights, the
modes, the collection patterns, what a pipeline reads, what is Sensitive) must
not import, directly, the layers above them: the panel, the MCP server, the
query layer, the web layer, the notebook, the other modules of
`beanie.platform.access` (service, accounts, principal ...), the auth models or the
database driver. Then the same code answers for the panel, the MCP and the
notebook.

This looks at the imports of each core module itself, every one of them, in
functions too, except the ones under `if TYPE_CHECKING:`. It does not follow
the chain: `beanie._sensitive` reads the models of the document layer
(`_odm.fields`), and that layer reaches the driver; that is the one known
exception below, with its reason. The list of core modules and of what they
may import grows only by a decision."""

from tests.ci.import_scan import imports_of
from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"

CORE = (
    "_modes.py",
    "_rights_patterns.py",
    "_rights.py",
    "_pipeline.py",
    "_sensitive.py",
)

# what a core module may import from `beanie` (exact modules and the modules
# under them)
ALLOWED = (
    "beanie._modes",
    "beanie._rights_patterns",
    "beanie._rights",
    "beanie._structure",
    "beanie.exceptions",
)

# (file, module) -> why the one import is allowed although it is not above
KNOWN = {
    ("_sensitive.py", "beanie._odm.fields.sensitive"): "what is Sensitive is "
    "decided by the field types of the document layer; the chain of that "
    "module reaches the driver (Link)",
    ("_sensitive.py", "beanie._odm.fields.sensitive_value"): "same",
    ("_sensitive.py", "beanie._odm.fields.link"): "same",
}

FORBIDDEN_OUTSIDE = ("pymongo", "motor", "starlette", "fastapi", "bson")


def refused(module: str, name: str = "") -> bool:
    if module.split(".")[0] in FORBIDDEN_OUTSIDE:
        return True
    if not module.startswith("beanie."):
        return False
    if (name, module) in KNOWN:
        return False
    return not any(
        module == ok or module.startswith(ok + ".") for ok in ALLOWED
    )


def package_of(name: str) -> str:
    return ".".join(["beanie", *name.removesuffix(".py").split("/")[:-1]])


def test_the_core_modules_exist():
    for name in CORE:
        assert (ROOT / name).is_file(), name


def test_the_core_imports_no_layer_above_it():
    found = [
        f"{name}:{line} imports {module}"
        for name in CORE
        for module, line in imports_of(
            (ROOT / name).read_text(encoding="utf8"), package_of(name)
        )
        if refused(module, name)
    ]
    assert found == []


def test_every_known_exception_is_still_used():
    used = {
        (name, module)
        for name in CORE
        for module, _ in imports_of(
            (ROOT / name).read_text(encoding="utf8"), package_of(name)
        )
    }
    assert set(KNOWN) <= used


def test_the_scan_sees_every_form():
    source = (
        "from typing import TYPE_CHECKING\n"
        "import pymongo\n"
        "from beanie.platform.admin import x\n"
        "from beanie.platform import explore\n"
        "from . import _service\n"
        "from ._accounts import Role\n"
        "if TYPE_CHECKING:\n"
        "    from beanie.platform.explore import y\n"
        "else:\n"
        "    from beanie.web import e\n"
        "if not TYPE_CHECKING:\n"
        "    from beanie.notebook import n\n"
        "try:\n"
        "    from beanie.platform.mcp import z\n"
        "except ImportError:\n"
        "    pass\n"
        "with open('f'):\n"
        "    import beanie.executors\n"
        "class C:\n"
        "    from beanie.fastapi import c\n"
        "def f():\n"
        "    from beanie.web import w\n"
    )
    seen = [m for m, _ in imports_of(source, "beanie.platform.access")]
    assert seen == [
        "typing",
        "pymongo",
        "beanie.platform.admin",
        "beanie.platform.admin.x",
        "beanie.platform",
        "beanie.platform.explore",
        "beanie.platform.access",
        "beanie.platform.access._service",
        "beanie.platform.access._accounts",
        "beanie.web",
        "beanie.notebook",
        "beanie.platform.mcp",
        "beanie.platform.mcp.z",
        "beanie.executors",
        "beanie.fastapi",
        "beanie.web",
    ]
    assert not refused("beanie.exceptions")
    assert not refused("beanie._rights_patterns")
    assert refused("beanie.auth._permissions")
