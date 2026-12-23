"""The guard of the tests rework (BEANI-491, BEANI-652; Tests-rules.md section
7, Tests-guard-spec.md). It reads every python file under tests/ with ast, runs
no test code and needs no database.

There is NO allow-list: every test file, old or new, passes from day one. The
rule engine is tests/support/rules.py; here it is tested on planted files in a
temporary tests/ tree (a failing and a passing sample for every rule) and then
run on the real tree.
"""

import ast
import inspect
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import pytest

from tests.support.layers import FOLDER_LAYERS, folder_markers
from tests.support.process import REPOSITORY
from tests.support.rules import (
    INIT_SUBJECT_FOLDERS,
    Rule,
    check_file,
    check_tree,
    registered_markers,
)

pytestmark = pytest.mark.unit

TESTS = REPOSITORY / "tests"
MARKERS = registered_markers(REPOSITORY / "pyproject.toml")

# built from parts so that this file holds no address itself
SCHEME = "mongodb" + "://"
LOCAL_PORT = "localhost" + ":" + "27017"
DEFAULT_DATABASE = "beanie" + "_db"
PORT = "po" + "rt"
HOST = "local" + "host"
ANY_HOST = "127.0" + ".0.1"
NOTE_MODEL = (
    "from beanie import Document\n\nclass Note(Document):\n    x: int\n\n"
)

LAYER = "import pytest\n\npytestmark = pytest.mark.unit\n\n"
DOCUMENT = "from beanie import Document\n\n"


@dataclass(frozen=True)
class Sample:
    """A planted file and the rule it breaks (`bad`), or nothing (`good`).
    `path` is the place under the planted tests/ folder; `extra` are other
    planted files (the target of an import, a conftest)."""

    rule: Rule
    source: str
    path: str = "area/test_sample.py"
    extra: dict[str, str] = field(default_factory=dict)


def plant(tmp_path: Path, sample: Sample) -> Path:
    root = tmp_path / "tests"
    files = {sample.path: sample.source, **sample.extra}
    for name, source in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
    return root


def rules_found(tmp_path: Path, sample: Sample) -> set[Rule]:
    root = plant(tmp_path, sample)
    found = check_tree(root, MARKERS)
    return {
        violation.rule
        for violations in found.values()
        for violation in violations
    }


def layered(source: str) -> str:
    return LAYER + source


NOTE_FILE = (
    "area/test_other.py",
    LAYER + DOCUMENT + "class Note(Document):\n    title: str\n",
)
HELPER_FILE = ("area/helper.py", "def make() -> int:\n    return 1\n")

BAD = [
    # M1: a model comes from another test file
    Sample(
        Rule.CROSS_FILE_IMPORT,
        layered("from tests.area.test_other import Note\n"),
        extra=dict([NOTE_FILE]),
    ),
    Sample(
        Rule.CROSS_FILE_IMPORT,
        layered("from tests.area import test_other\n"),
        extra=dict([NOTE_FILE]),
    ),
    Sample(
        Rule.CROSS_FILE_IMPORT,
        layered("import tests.area.test_other\n"),
        extra=dict([NOTE_FILE]),
    ),
    Sample(
        Rule.CROSS_FILE_IMPORT,
        layered("from .test_other import Note\n"),
        extra=dict([NOTE_FILE]),
    ),
    Sample(
        Rule.CROSS_FILE_IMPORT,
        layered("from tests.area.nowhere import Note\n"),
    ),
    Sample(
        Rule.CROSS_FILE_IMPORT,
        layered("from tests.conftest import Thing\n"),
        extra={"conftest.py": "Thing = 1\n"},
    ),
    # M1: models.py, a model in a conftest or a helper
    Sample(Rule.MODELS_FILE, "X = 1\n", path="area/models.py"),
    Sample(Rule.MODELS_FILE, "X = 1\n", path="typing/models.py"),
    Sample(Rule.MODELS_FILE, "X = 1\n", path="area/_shapes.py"),
    Sample(
        Rule.SHARED_MODEL,
        DOCUMENT + "class Note(Document):\n    title: str\n",
        path="area/conftest.py",
    ),
    Sample(
        Rule.SHARED_MODEL,
        "from pydantic import BaseModel\n\nclass Part(BaseModel):\n    x: int\n",
        path="area/helper.py",
    ),
    Sample(
        Rule.SHARED_MODEL,
        DOCUMENT
        + "class Note(Document):\n    title: str\n\nclass NoteWithTags(Note):\n    tags: list[str]\n",
        path="support/thing.py",
    ),
    # monkeypatch beyond setenv and delenv
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a(monkeypatch):\n    monkeypatch.setattr(int, 'x', 1)\n"
        ),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a(monkeypatch):\n    monkeypatch.setitem({}, 'x', 1)\n"
        ),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a(monkeypatch, tmp_path):\n    monkeypatch.chdir(tmp_path)\n"
        ),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a(monkeypatch):\n    monkeypatch.syspath_prepend('x')\n"
        ),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a(monkeypatch):\n    monkeypatch.delattr(int, 'x')\n"
        ),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered("def test_a(monkeypatch):\n    helper(monkeypatch)\n"),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a():\n    with pytest.MonkeyPatch.context() as m:\n        m.setenv('A', '1')\n"
        ),
    ),
    # mocks
    Sample(Rule.MOCK, layered("import unittest.mock\n")),
    Sample(Rule.MOCK, layered("from unittest import mock\n")),
    Sample(Rule.MOCK, layered("from unittest.mock import MagicMock\n")),
    Sample(
        Rule.MOCK, layered("from unittest.mock import AsyncMock as Fake\n")
    ),
    Sample(Rule.MOCK, layered("import mock\n")),
    Sample(Rule.MOCK, layered("import pytest_mock\n")),
    Sample(Rule.MOCK, layered("def test_a(mocker):\n    pass\n")),
    # M3: a model changed after its class statement
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nNote.title = 'x'\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nNote.model_fields['x'] = 1\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nNote.Settings.name = 'x'\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\ndel Note.title\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT + "class Note(Document):\n    n: int\n\nNote.n += 1\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nsetattr(Note, 'title', 1)\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nclass SoftNote(Note):\n    pass\n\ndelattr(SoftNote, 'title')\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\ndef test_a():\n    Note.title = 'x'\n"
        ),
    ),
    # M2: names
    Sample(
        Rule.MODEL_NAME,
        layered(DOCUMENT + "class TestNote(Document):\n    title: str\n"),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(DOCUMENT + "class Item2(Document):\n    title: str\n"),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(
            "from pydantic import BaseModel\n\nclass Owner1(BaseModel):\n    name: str\n"
        ),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(DOCUMENT + "class Order123Line(Document):\n    title: str\n"),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(DOCUMENT + "class Svc1149(Document):\n    title: str\n"),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(DOCUMENT + "class Hooked_1658(Document):\n    title: str\n"),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nclass Note3(Note):\n    pass\n"
        ),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(DOCUMENT + "class NoteSettings(Document):\n    title: str\n"),
    ),
    # M4: a fixed address or database name
    Sample(Rule.FIXED_ADDRESS, layered(f"DSN = '{SCHEME}host/db'\n")),
    Sample(Rule.FIXED_ADDRESS, layered(f"HOST = '{LOCAL_PORT}'\n")),
    Sample(Rule.FIXED_ADDRESS, layered(f"NAME = '{DEFAULT_DATABASE}'\n")),
    Sample(Rule.FIXED_ADDRESS, layered("URL = 'redis" + "://cache:6379'\n")),
    Sample(Rule.FIXED_ADDRESS, layered(f"URL = f'{SCHEME}{{host}}/x'\n")),
    Sample(
        Rule.FIXED_ADDRESS,
        "import pytest\nDSN = '" + SCHEME + "host'\n",
        path="area/conftest.py",
    ),
    # M4: init_beanie called directly, init in an autouse fixture
    Sample(
        Rule.DIRECT_INIT,
        layered(
            "from beanie import init_beanie\n\nasync def test_a(db):\n    await init_beanie(database=db, document_models=[])\n"
        ),
    ),
    Sample(
        Rule.DIRECT_INIT,
        layered(
            "import beanie\n\nasync def test_a(db):\n    await beanie.init_beanie(database=db, document_models=[])\n"
        ),
    ),
    Sample(
        Rule.DIRECT_INIT,
        layered(
            "from beanie.testing import init_test_db\n\nasync def test_a():\n    async with init_test_db([]):\n        pass\n"
        ),
    ),
    Sample(
        Rule.AUTOUSE_INIT,
        layered(
            "from tests.support.database import init\n\n@pytest.fixture(autouse=True)\nasync def bound():\n    async with init():\n        yield\n"
        ),
    ),
    Sample(
        Rule.AUTOUSE_INIT,
        layered(
            "from tests.support.database import init\n\n@pytest.fixture(autouse=True, scope='module')\nasync def bound():\n    async with init():\n        yield\n"
        ),
    ),
    # a test file with no layer (an environment marker is not a layer)
    Sample(Rule.NO_LAYER, "def test_a():\n    pass\n"),
    Sample(
        Rule.NO_LAYER,
        "import pytest\n\npytestmark = pytest.mark.slow\n\ndef test_a():\n    pass\n",
    ),
    Sample(
        Rule.NO_LAYER,
        "import pytest\n\n@pytest.mark.unit\ndef test_a():\n    pass\n",
    ),
    # a marker nobody registered
    Sample(
        Rule.UNKNOWN_MARKER,
        layered("@pytest.mark.fancy\ndef test_a():\n    pass\n"),
    ),
    Sample(
        Rule.UNKNOWN_MARKER,
        "import pytest\n\npytestmark = [pytest.mark.unit, pytest.mark.fancy]\n",
    ),
    # a task number in a folder name
    Sample(
        Rule.TASK_NUMBER_FOLDER, layered(""), path="errors_1874/test_sample.py"
    ),
    Sample(
        Rule.TASK_NUMBER_FOLDER, layered(""), path="actions_c8/test_sample.py"
    ),
    Sample(
        Rule.TASK_NUMBER_FOLDER,
        layered(""),
        path="odm/write_wp1/test_sample.py",
    ),
    # aliases and disguised patches
    Sample(
        Rule.MODEL_NAME,
        layered(
            "from beanie import Document as Doc\n\nclass Foo3(Doc):\n    title: str\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nM = Note\nM.title = 'x'\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\ntype(Note).title = 'x'\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nobject.__setattr__(Note, 'title', 1)\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nNote.model_fields.pop('title')\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nNote.model_fields.update({})\n"
        ),
    ),
    Sample(Rule.MONKEYPATCH, layered("from pytest import MonkeyPatch\n")),
    Sample(
        Rule.MONKEYPATCH,
        layered("from _pytest.monkeypatch import MonkeyPatch as M\n"),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a(request):\n    request.getfixturevalue('monkeypatch')\n"
        ),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered("from _pytest.monkeypatch import derive_importpath\n"),
    ),
    Sample(Rule.MONKEYPATCH, layered("import _pytest.monkeypatch\n")),
    Sample(
        Rule.MOCK,
        layered(
            "import unittest\n\ndef test_a():\n    unittest.mock.patch('x')\n"
        ),
    ),
    Sample(
        Rule.MOCK,
        layered(
            "import importlib\n\nm = importlib.import_module('unittest.mock')\n"
        ),
    ),
    Sample(
        Rule.MOCK,
        layered(
            "@pytest.mark.usefixtures('mocker')\ndef test_a():\n    pass\n"
        ),
    ),
    Sample(Rule.FIXED_ADDRESS, layered("HOST = '127.0.0.1" + ":9'\n")),
    Sample(Rule.FIXED_ADDRESS, layered("HOST = 'localhost" + ":9'\n")),
    Sample(Rule.FIXED_ADDRESS, layered("HOST = '[::1]" + ":8080'\n")),
    Sample(Rule.FIXED_ADDRESS, layered("HOST = '10.0.0.5" + ":7000'\n")),
    Sample(
        Rule.FIXED_ADDRESS,
        layered("def test_a(mongo_client):\n    return mongo_client.shop\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            "def test_a(mongo_client):\n    return mongo_client['shop']\n"
        ),
    ),
    Sample(
        Rule.DIRECT_INIT,
        layered(
            "from beanie import init_beanie as bind\n\nasync def test_a(db):\n    await bind(database=db, document_models=[])\n"
        ),
    ),
    Sample(
        Rule.DIRECT_INIT,
        layered(
            "import functools\nfrom beanie import init_beanie\n\nrun = functools.partial(init_beanie, document_models=[])\n"
        ),
    ),
    Sample(
        Rule.DIRECT_INIT,
        layered("import beanie\n\nrun = getattr(beanie, 'init_beanie')\n"),
    ),
    Sample(
        Rule.AUTOUSE_INIT,
        layered(
            "from tests.support.database import init as bind\n\n@pytest.fixture(autouse=True)\nasync def bound():\n    async with bind():\n        yield\n"
        ),
    ),
    Sample(
        Rule.AUTOUSE_INIT,
        layered(
            "from tests.support.database import init\n\ndef start():\n    return init()\n\n@pytest.fixture(autouse=True)\nasync def bound():\n    async with start():\n        yield\n"
        ),
    ),
    Sample(
        Rule.AUTOUSE_INIT,
        "import pytest\nfrom tests.support.database import init\n\npytestmark = [pytest.mark.unit, pytest.mark.usefixtures('bound')]\n\n@pytest.fixture\nasync def bound():\n    async with init():\n        yield\n",
    ),
    # names with a task number
    Sample(
        Rule.TASK_NUMBER_FOLDER,
        layered(""),
        path="odm/write1125/test_sample.py",
    ),
    Sample(
        Rule.TASK_NUMBER_FOLDER,
        layered(""),
        path="odm/binding1908/test_sample.py",
    ),
    Sample(
        Rule.TASK_NUMBER_FOLDER, layered(""), path="odm/wp-1881/test_sample.py"
    ),
    Sample(
        Rule.TASK_NUMBER_FOLDER, layered(""), path="odm/wp_a/test_sample.py"
    ),
    Sample(
        Rule.TASK_NUMBER_FILE, layered(""), path="area/test_sync_page_423.py"
    ),
    Sample(Rule.TASK_NUMBER_FILE, layered(""), path="area/test_write1125.py"),
    Sample(
        Rule.TASK_NUMBER_FILE, layered(""), path="area/test_guide_parity_d2.py"
    ),
    # a skip because a file of the repository is missing
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "from pathlib import Path\n\ndef test_a():\n    if not Path('x').exists():\n        pytest.skip('x is not here')\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "from pathlib import Path\n\n@pytest.mark.skipif(not Path('x').is_dir(), reason='no x')\ndef test_a():\n    pass\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "from pathlib import Path\n\n@pytest.mark.parametrize('page', Path('docs').glob('*.md'))\ndef test_a(page):\n    pass\n"
        ),
    ),
    # round 2: fixed ports, fixed hosts, fixed database names
    Sample(Rule.FIXED_ADDRESS, layered(f"{PORT.upper()} = 8000\n")),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t():\n    return dict({PORT}=8000)\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t({PORT}=8000):\n    return {PORT}\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(run):\n    run(['x', '--{PORT}', '8000'])\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(run):\n    run(['x', '--{PORT}=8000'])\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"CODE = 'serve(host=1, {PORT}=9000)'\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered("def t(c):\n    return c.get_database('mydb')\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            "from tests.support.database import init\n\n"
            "async def t():\n    async with init(name='mydb'):\n        pass\n"
        ),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered("def t(client):\n    return client['mydb']\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(p):\n    return f'http://{HOST}:{{p}}/'\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(p):\n    return 'http://{ANY_HOST}:' + str(p)\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(p):\n    return 'http://{HOST}:%d' % p\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(p):\n    return 'http://{HOST}:{{}}'.format(p)\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(run):\n    run(host='{HOST}')\n"),
    ),
    # round 2: process wide state
    Sample(
        Rule.GLOBAL_STATE,
        layered("import sys\n\ndef t():\n    sys.modules['x'] = 1\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered("import sys\n\ndef t():\n    sys.modules.pop('x')\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered(
            "import sys\n\ndef t():\n    sys.modules.setdefault('x', 1)\n"
        ),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered("import sys\n\ndef t():\n    del sys.modules['x']\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered(
            "class A:\n    pass\n\ndef t():\n    A.__init__ = lambda s: None\n"
        ),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered("import socket\n\ndef t(f):\n    socket.socket = f\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered(
            "from decimal import Context\n\ndef t():\n    Context.prec = 3\n"
        ),
    ),
    # round 2: a path built from the place of the test file
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nROOT = Path(__file__).parents[2]\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nROOT = Path(__file__).resolve().parent.parent\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "import os\n\nROOT = os.path.dirname(os.path.dirname(__file__))\n"
        ),
    ),
    # round 2: mock under another name
    Sample(
        Rule.MOCK,
        layered("import unittest as ut\n\ndef t():\n    ut.mock.patch('x')\n"),
    ),
    Sample(
        Rule.MOCK,
        layered(
            "from importlib import import_module as im\n\nim('unittest.mock')\n"
        ),
    ),
    # round 2: a model changed under another name
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            "from beanie import Document as D1\n\nD2 = D1\n\nclass Foo(D2):\n    x: int\n\nFoo.x = 1\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(NOTE_MODEL + "M: type = Note\nM.x = 1\n"),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(NOTE_MODEL + "M, K = Note, 1\nM.x = 1\n"),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(NOTE_MODEL + "for M in [Note]:\n    M.x = 1\n"),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(NOTE_MODEL + "(M := Note).x = 1\n"),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(NOTE_MODEL + "(M := Note)\nM.x = 1\n"),
    ),
    # round 2: a skip because a file is missing, found through a variable
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "import os\n\ndef test_a():\n    if not os.path.isfile('x'):\n        pytest.skip('no')\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "import os\n\ndef test_a():\n    if 'x' not in os.listdir('.'):\n        pytest.skip('no')\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "from pathlib import Path\n\nTHERE = Path('x').exists()\n\n@pytest.mark.skipif(not THERE, reason='r')\ndef test_a():\n    pass\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "from pathlib import Path\n\nPAGES = sorted(Path('docs').glob('*.md'))\n\n@pytest.mark.parametrize('page', PAGES)\ndef test_a(page):\n    pass\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "import os\n\n@pytest.mark.parametrize('name', os.listdir('.'))\ndef test_a(name):\n    pass\n"
        ),
    ),
    # round 2: work package words in a folder name, an aliased autouse
    Sample(Rule.TASK_NUMBER_FOLDER, layered(""), path="wave0/test_sample.py"),
    Sample(Rule.TASK_NUMBER_FOLDER, layered(""), path="stage2/test_sample.py"),
    Sample(
        Rule.TASK_NUMBER_FOLDER, layered(""), path="area/batch3/test_sample.py"
    ),
    Sample(
        Rule.AUTOUSE_INIT,
        layered(
            "from pytest import fixture as fx\n"
            "from tests.support.database import init\n\n"
            "@fx(autouse=True)\nasync def bound():\n    async with init():\n        yield\n"
        ),
    ),
    # round 4: a repo root counted up through variables and other spellings
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nHERE = Path(__file__).parent\nROOT = HERE.parent\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nHERE = Path(__file__).parent\nROOT = HERE.parents[1]\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nME = Path(__file__).resolve()\nROOT = ME.parents[2]\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "import os\n\nROOT = os.path.abspath(os.path.join(__file__, '..', '..'))\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "import os\n\nROOT = os.path.join(os.path.dirname(__file__), '..', '..')\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nROOT = Path(__file__) / '..' / '..'\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered("ROOT = __file__.rsplit('/', 2)[0]\n"),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "import beanie\nfrom pathlib import Path\n\nROOT = Path(beanie.__file__).parent.parent\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nTESTS = Path(__file__).parents[1]\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered("PARTS = __file__.rsplit('/', 2)\n"),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nHERE = Path(__file__).parent\nHERE = HERE.parent\n"
        ),
    ),
    # round 4: ports and addresses in other spellings
    Sample(
        Rule.FIXED_ADDRESS,
        layered("def t(run):\n    run(['x', '-p', '8000'])\n"),
    ),
    Sample(Rule.FIXED_ADDRESS, layered(f"CFG = {{'{PORT}': 8000}}\n")),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(o):\n    o.{PORT} = 8000\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(s):\n    s.bind(('{ANY_HOST}', 8000))\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            "import socket\n\ndef t():\n    return socket.create_connection(('db.example.org', 80))\n"
        ),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            f"import asyncio\n\nasync def t():\n    return await asyncio.open_connection('{ANY_HOST}', 8000)\n"
        ),
    ),
    # round 4: the process environment
    Sample(
        Rule.GLOBAL_STATE,
        layered("import os\n\ndef t():\n    os.environ['X'] = '1'\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered("import os\n\ndef t():\n    os.environ.update({'X': '1'})\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered("import os\n\ndef t():\n    os.environ.pop('X')\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered("import os\n\ndef t():\n    del os.environ['X']\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered("import os\n\ndef t():\n    os.putenv('X', '1')\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered("import os\n\ndef t():\n    os.unsetenv('X')\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered(
            "from os import environ\n\ndef t():\n    environ['X'] = '1'\n"
        ),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered(
            "import os\n\nENV = os.environ\n\ndef t():\n    ENV['X'] = '1'\n"
        ),
    ),
    # round 4: a skip because a folder is empty, other spellings
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "import glob\n\n@pytest.mark.parametrize('p', glob.iglob('*.md'))\ndef test_a(p):\n    pass\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "from pathlib import Path\n\n@pytest.fixture(params=sorted(Path('docs').glob('*.md')))\ndef page(request):\n    return request.param\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "import os\n\nNAMES = os.listdir('docs')\n\n@pytest.fixture(params=NAMES)\ndef page(request):\n    return request.param\n"
        ),
    ),
    Sample(Rule.TASK_NUMBER_FILE, layered(""), path="area/test_x_1929.py"),
    # round 5: the port is the third argument of start_server, and more
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            f"import asyncio\n\nasync def t():\n    return await asyncio.start_server(None, '{ANY_HOST}', 9000)\n"
        ),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            f"async def t(loop):\n    return await loop.create_server(None, '{ANY_HOST}', 9000)\n"
        ),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(s):\n    s.bind(address=('{ANY_HOST}', 8000))\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(f"def t(s):\n    s.connect_ex(('{ANY_HOST}', 8000))\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            f"async def t(h):\n    return await open_connection(host=h, {PORT}=8000)\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "import os\n\nROOT = os.path.join(os.path.dirname(__file__), os.pardir, os.pardir)\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nROOT = Path(__file__).with_name('x').parent.parent\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nROOT = Path(__file__).parent.joinpath('..', '..')\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nHERE = Path(__file__).parent\nHERE /= '..'\n"
        ),
    ),
]

GOOD = [
    # imports
    Sample(
        Rule.CROSS_FILE_IMPORT,
        layered("from tests.area.helper import make\n"),
        extra=dict([HELPER_FILE]),
    ),
    Sample(
        Rule.CROSS_FILE_IMPORT,
        layered("from tests.support.process import run_python\n"),
    ),
    Sample(
        Rule.CROSS_FILE_IMPORT,
        layered(
            "import tests.support.database\nimport pytest\nfrom pydantic import BaseModel\n"
        ),
    ),
    Sample(
        Rule.MODELS_FILE,
        layered("X = 1\n"),
        path="area/test_models_of_users.py",
    ),
    Sample(
        Rule.SHARED_MODEL, "class Plain:\n    x = 1\n", path="area/helper.py"
    ),
    Sample(
        Rule.SHARED_MODEL,
        "import pytest\n\n@pytest.fixture\ndef number() -> int:\n    return 1\n",
        path="area/conftest.py",
    ),
    Sample(
        Rule.SHARED_MODEL,
        layered(DOCUMENT + "class Note(Document):\n    title: str\n"),
        path="area/test_note.py",
    ),
    Sample(
        Rule.SHARED_MODEL,
        DOCUMENT + "class Article(Document):\n    title: str\n",
        path="typing/find.py",
    ),
    # monkeypatch
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a(monkeypatch):\n    monkeypatch.setenv('A', '1')\n    monkeypatch.delenv('A')\n"
        ),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a(monkeypatch):\n    monkeypatch.delenv('A', raising=False)\n"
        ),
    ),
    # no mocks
    Sample(
        Rule.MOCK,
        layered(
            "import unittest\nfrom unittest import TestCase\nimport json\n"
        ),
    ),
    Sample(Rule.MOCK, layered("def test_a(tmp_path, capsys):\n    pass\n")),
    # class mutation
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\ndef test_a():\n    note = Note(title='a')\n    note.title = 'b'\n    note.__dict__['x'] = 1\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            "class Counter:\n    count = 0\n\nCounter.count += 1\nsetattr(Counter, 'count', 3)\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nclass NoteWithTags(Note):\n    tags: list[str] = []\n"
        ),
    ),
    # names
    Sample(
        Rule.MODEL_NAME,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\nclass NoteWithTags(Note):\n    tags: list[str] = []\n"
        ),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(
            "from pydantic import BaseModel\n\nclass Oauth2Client(BaseModel):\n    name: str\n\nclass Point3D(BaseModel):\n    x: int\n"
        ),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered("class TestThing:\n    def test_a(self):\n        pass\n"),
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\n    class Settings:\n        name = 'notes'\n"
        ),
    ),
    # addresses
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            "import os\n\nDSN = os.environ['MONGODB_DSN']\nHOST = 'localhost'\n"
        ),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            f'def test_a():\n    """A page shows {SCHEME}host/db as an example."""\n'
        ),
    ),
    # init
    Sample(
        Rule.DIRECT_INIT,
        layered(
            "from tests.support.database import init\n\nasync def test_a():\n    async with init():\n        pass\n"
        ),
    ),
    Sample(
        Rule.DIRECT_INIT,
        layered(
            "from beanie import init_beanie\n\nasync def test_a(db):\n    await init_beanie(database=db, document_models=[])\n"
        ),
        path=f"{INIT_SUBJECT_FOLDERS[0]}/test_sample.py",
    ),
    Sample(
        Rule.AUTOUSE_INIT,
        layered(
            "from tests.support.database import init\n\n@pytest.fixture\nasync def bound():\n    async with init():\n        yield\n"
        ),
    ),
    Sample(
        Rule.AUTOUSE_INIT,
        layered("@pytest.fixture(autouse=True)\ndef quiet():\n    yield\n"),
    ),
    # layers
    Sample(
        Rule.NO_LAYER,
        "import pytest\n\npytestmark = pytest.mark.contract\n\ndef test_a():\n    pass\n",
    ),
    Sample(
        Rule.NO_LAYER,
        "import pytest\n\npytestmark = [pytest.mark.slow, pytest.mark.e2e]\n\ndef test_a():\n    pass\n",
    ),
    Sample(
        Rule.NO_LAYER,
        "def test_a():\n    pass\n",
        path="admin/process/test_sample.py",
    ),
    Sample(
        Rule.NO_LAYER,
        "def test_a():\n    pass\n",
        path="admin/visual/test_sample.py",
    ),
    Sample(
        Rule.NO_LAYER, "def test_a():\n    pass\n", path="ci/test_sample.py"
    ),
    Sample(Rule.NO_LAYER, "VALUE = 1\n", path="area/helper.py"),
    # markers
    Sample(
        Rule.UNKNOWN_MARKER,
        layered(
            "@pytest.mark.replica_set\n@pytest.mark.parametrize('x', [1])\n@pytest.mark.skipif(False, reason='x')\ndef test_a(x):\n    pass\n"
        ),
    ),
    # folders
    Sample(
        Rule.TASK_NUMBER_FOLDER,
        layered(""),
        path="odm/documents/test_sample.py",
    ),
    Sample(
        Rule.TASK_NUMBER_FOLDER, layered(""), path="auth/oauth2/test_sample.py"
    ),
    Sample(
        Rule.TASK_NUMBER_FOLDER,
        layered(""),
        path="odm/soft_delete/test_sample.py",
    ),
    Sample(
        Rule.MODEL_NAME,
        layered(
            "from beanie import Document as Doc\n\nclass Note(Doc):\n    title: str\n"
        ),
    ),
    Sample(
        Rule.CLASS_MUTATION,
        layered(
            DOCUMENT
            + "class Note(Document):\n    title: str\n\ndef test_a():\n    note = Note(title='a')\n    other = note\n    other.title = 'b'\n    tags = {}\n    tags.pop('x', None)\n"
        ),
    ),
    Sample(
        Rule.MONKEYPATCH,
        layered(
            "def test_a(request):\n    request.getfixturevalue('tmp_path')\n"
        ),
    ),
    Sample(
        Rule.MOCK,
        layered("import importlib\n\nm = importlib.import_module('json')\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered("def test_a(mongo_client):\n    return mongo_client.admin\n"),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            "def test_a(mongo_client, name):\n    return mongo_client[name]\n"
        ),
    ),
    Sample(
        Rule.DIRECT_INIT,
        layered(
            "from beanie import init_beanie as bind\n\nasync def test_a(db):\n    await bind(database=db, document_models=[])\n"
        ),
        path=f"{INIT_SUBJECT_FOLDERS[1]}/test_sample.py",
    ),
    Sample(
        Rule.AUTOUSE_INIT,
        layered(
            "def start():\n    return 1\n\n@pytest.fixture(autouse=True)\ndef quiet():\n    start()\n    yield\n"
        ),
    ),
    Sample(
        Rule.TASK_NUMBER_FILE, layered(""), path="area/test_oauth2_client.py"
    ),
    Sample(Rule.TASK_NUMBER_FILE, layered(""), path="area/test_sync_page.py"),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "def test_a():\n    if False:\n        pytest.skip('never')\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "@pytest.mark.parametrize('x', [1, 2])\n@pytest.mark.skipif(True, reason='r')\ndef test_a(x):\n    pass\n"
        ),
    ),
    # round 2
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            f"def t({PORT}=0, client=None):\n    return client['admin'], {PORT}\n"
        ),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered("def t(c, name):\n    return c.get_database(name)\n"),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered(
            "import sys\n\nclass A:\n    pass\n\ndef t(a):\n    a.__init__ = 1\n    return sys.modules.get('x'), 'y' in sys.modules\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nDATA = Path(__file__).parent / 'data'\nHERE = Path(__file__).parents[0]\n"
        ),
    ),
    # round 4
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "import os\nfrom pathlib import Path\n\nHERE = Path(__file__).parent\nDATA = HERE / 'data'\nUP = os.path.join(os.path.dirname(__file__), 'data')\n"
        ),
    ),
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            f"def t(s):\n    s.bind(('{ANY_HOST}', 0))\n    return {{'{PORT}': 0}}\n"
        ),
    ),
    Sample(
        Rule.GLOBAL_STATE,
        layered(
            "import os\nfrom os import environ\n\ndef t():\n    return os.environ.get('X'), 'Y' in environ, dict(os.environ)\n"
        ),
    ),
    Sample(
        Rule.MISSING_FILE_SKIP,
        layered(
            "@pytest.fixture(params=['a', 'b'])\ndef kind(request):\n    return request.param\n"
        ),
    ),
    Sample(
        Rule.TASK_NUMBER_FILE, layered(""), path="area/test_sha256_digest.py"
    ),
    Sample(Rule.TASK_NUMBER_FILE, layered(""), path="area/test_hs256_foo.py"),
    Sample(Rule.TASK_NUMBER_FILE, layered(""), path="area/test_md5_sum.py"),
    Sample(
        Rule.TASK_NUMBER_FOLDER, layered(""), path="area/sha256/test_sample.py"
    ),
    # round 5
    Sample(
        Rule.FIXED_ADDRESS,
        layered(
            "async def t(callback, host):\n    return await start_server(callback, host, 0)\n"
        ),
    ),
    Sample(
        Rule.REPO_ROOT_PATH,
        layered(
            "from pathlib import Path\n\nDATA = Path(__file__).with_name('x').parent / 'data'\nMORE = Path(__file__).parent.joinpath('data', 'x')\n"
        ),
    ),
]


@pytest.mark.parametrize("sample", BAD, ids=lambda sample: sample.rule.value)
def test_a_planted_file_that_breaks_a_rule_is_found(tmp_path, sample):
    assert rules_found(tmp_path, sample) == {sample.rule}


@pytest.mark.parametrize("sample", GOOD, ids=lambda sample: sample.rule.value)
def test_a_planted_file_that_follows_the_rule_is_clean(tmp_path, sample):
    assert rules_found(tmp_path, sample) == set()


def test_every_rule_has_a_failing_and_a_passing_sample():
    assert {sample.rule for sample in BAD} == set(Rule)
    assert {sample.rule for sample in GOOD} == set(Rule)


def test_a_violation_names_the_file_the_line_and_the_rule(tmp_path):
    sample = Sample(Rule.MOCK, layered("\n\nimport unittest.mock\n"))
    found = check_tree(plant(tmp_path, sample), MARKERS)
    assert list(found) == ["area/test_sample.py"]
    [violation] = found["area/test_sample.py"]
    assert (violation.rule, violation.line) == (Rule.MOCK, 7)
    assert "unittest.mock" in violation.text


def test_a_single_file_can_be_checked_alone(tmp_path):
    sample = Sample(Rule.MOCK, layered("import unittest.mock\n"))
    root = plant(tmp_path, sample)
    found = check_file(root / sample.path, root, MARKERS)
    assert [violation.rule for violation in found] == [Rule.MOCK]


def test_the_init_subject_folders_are_folders_of_tests():
    assert INIT_SUBJECT_FOLDERS
    assert all(not name.startswith("tests/") for name in INIT_SUBJECT_FOLDERS)


def test_the_layer_and_environment_markers_are_registered():
    layers = {
        "unit",
        "feature",
        "scenario",
        "contract",
        "e2e",
        "browser",
        "visual",
    }
    environment = {
        "slow",
        "container",
        "replica_set",
        "standalone",
        "mongo_version",
        "queryable_encryption",
        "crypto",
        "cache_server",
        "atlas",
        "model_key",
    }
    assert (layers | environment) <= MARKERS


def test_there_is_no_allow_list():
    """No file of the repository is an allow-list of the guard, and the
    guard takes no list of files to let through: a file that breaks a rule
    is reported, always."""
    assert not (TESTS / "ci" / "new_tests_allowlist.txt").exists()
    for function in (check_file, check_tree):
        assert list(inspect.signature(function).parameters) in (
            ["path", "root", "registered"],
            ["root", "registered"],
        )


def test_a_file_that_was_clean_before_is_reported_when_it_breaks_a_rule(
    tmp_path,
):
    sample = Sample(Rule.MOCK, layered("import unittest.mock\n"))
    root = plant(tmp_path, sample)
    assert check_tree(root, MARKERS)
    (root / sample.path).write_text(layered("X = 1\n"), encoding="utf-8")
    assert check_tree(root, MARKERS) == {}


def test_every_file_under_tests_follows_the_rules():
    broken = check_tree(TESTS, MARKERS)
    report = [
        f"{name}:{violation.line}: {violation.rule.value}: {violation.text}"
        for name, violations in sorted(broken.items())
        for violation in violations
    ]
    assert report == [], "\n".join(report)


def test_fastapi_folder_has_no_default_layer(tmp_path):
    """tests/fastapi/ holds unit, feature, scenario, contract, and e2e tests,
    so it must not stamp every file with Layer.CONTRACT (BEANI-652)."""
    assert "fastapi" not in FOLDER_LAYERS
    assert folder_markers(PurePosixPath("fastapi")) == ()
    assert folder_markers(PurePosixPath("fastapi/process")) == ("e2e", "slow")
    sample = Sample(
        Rule.NO_LAYER,
        "def test_a():\n    pass\n",
        path="fastapi/test_plain.py",
    )
    root = plant(tmp_path, sample)
    found = check_file(root / sample.path, root, MARKERS)
    assert [violation.rule for violation in found] == [Rule.NO_LAYER]


def test_fastapi_signature_contract_declares_explicit_contract_marker():
    """tests/fastapi/test_signature_contract.py must declare its contract
    layer explicitly once tests/fastapi/ has no folder default (BEANI-652)."""
    path = TESTS / "fastapi" / "test_signature_contract.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    contract_marks = [
        node.lineno
        for stmt in tree.body
        if isinstance(stmt, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "pytestmark"
            for target in stmt.targets
        )
        for node in ast.walk(stmt.value)
        if isinstance(node, ast.Attribute)
        and node.attr == "contract"
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "mark"
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id == "pytest"
    ]
    assert contract_marks, (
        "tests/fastapi/test_signature_contract.py must declare "
        "pytestmark = pytest.mark.contract"
    )
