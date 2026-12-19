"""The code map: what uses what, what an edit breaks, which files fit a task."""
from __future__ import annotations

import time

import pytest

from services import code_locate
from services.code_graph import CodeGraph, syntax_error
from services.github_app import TreeEntry
from services.workspace import Workspace, WorkspaceError

PY = {
    "api/app/__init__.py": "",
    "api/app/billing.py": (
        "import os\n\nRATE = 2\n\ndef charge(n):\n    return n * RATE\n\n"
        "class Invoice:\n    def total(self):\n        return self.tax() + 1\n\n    def tax(self):\n        return 0\n"
    ),
    "api/app/shortcuts.py": "from .billing import charge\n",
    "api/app/views.py": (
        "from app.shortcuts import charge as bill\nfrom app import billing\n\n"
        "def view(charge_count):\n    bill(1)\n    billing.charge(2)\n    return billing.Invoice().total()\n"
    ),
    "api/app/copy.py": "import copy\n",
    "api/app/other.py": "def charge():\n    pass\n\ncharge()\n",
}
TS = {
    "web/tsconfig.json": '{\n  // aliases\n  "compilerOptions": {"paths": {"@/*": ["./*"]},},\n}',
    "web/lib/money.ts": "export const format = (n: number) => `$${n}`;\nexport type Money = number;\nfunction hidden() {}\n",
    "web/lib/index.ts": 'export * from "./money";\nexport { format as pretty } from "./money";\n',
    "web/ui/Price.tsx": (
        'import { format, type Money } from "@/lib";\nimport * as money from "../lib/money.js";\n'
        "export default function Price({ n }: { n: Money }) {\n  return <b>{format(n)}{money.format(n)}</b>;\n}\n"
    ),
    "web/ui/Page.tsx": 'import P from "./Price";\nimport { pretty } from "@/lib";\nexport const Page = () => <P n={pretty(1)} />;\n',
}


def certain(files, path, name):
    return CodeGraph(files).usages(path, name)[0]


def test_python_uses_are_followed_through_aliases_modules_and_reexports():
    assert certain(PY, "api/app/billing.py", "charge") == [
        ("api/app/shortcuts.py", 1), ("api/app/views.py", 1), ("api/app/views.py", 5), ("api/app/views.py", 6),
    ]  # and not other.py's own charge()
    assert certain(PY, "api/app/billing.py", "RATE") == [("api/app/billing.py", 6)]


def test_methods_split_into_certain_and_possible():
    sure, maybe = CodeGraph(PY).usages("api/app/billing.py", "Invoice.tax")
    assert sure == [("api/app/billing.py", 10)]
    assert CodeGraph(PY).usages("api/app/billing.py", "Invoice.total") == ([], [("api/app/views.py", 7)])
    assert maybe == []


def test_typescript_uses_are_followed_through_barrels_aliases_and_default_exports():
    assert certain(TS, "web/lib/money.ts", "format") == [
        ("web/lib/index.ts", 2), ("web/ui/Page.tsx", 2), ("web/ui/Page.tsx", 3),
        ("web/ui/Price.tsx", 1), ("web/ui/Price.tsx", 4),
    ]
    assert ("web/ui/Page.tsx", 3) in certain(TS, "web/ui/Price.tsx", "Price")
    assert CodeGraph(TS).importers("web/lib/money.ts") == ["web/lib/index.ts", "web/ui/Price.tsx"]


def test_a_module_named_like_a_library_is_not_the_library():
    graph = CodeGraph(PY)
    assert graph.resolve("api/app/copy.py", "copy") is None
    assert graph.resolve("api/app/views.py", "os") is None
    assert graph.broken_references() == CodeGraph(TS).broken_references() == set()


@pytest.mark.parametrize(("path", "source", "broken"), [
    ("a.py", "def f(:\n", True), ("a.py", "x = 1\n", False),
    ("a.tsx", "const a = <b>;\n", True), ("a.ts", "let a: string = 'x'\n", False),
    ("a.json", "{,}", True), ("a.json", "[]", False), ("a.css", "}}}", False),
])
def test_syntax_errors(path, source, broken):
    assert bool(syntax_error(path, source)) is broken


def test_calls_on_a_shared_instance_are_possible_uses():
    files = {
        "db.py": "class Client:\n    def query(self): pass\n\nclass Other:\n    def query(self): pass\n\nclient = Client()\n",
        "use.py": "from db import client, Other\nimport db\nclient.query()\nOther.query()\ndb.query()\n",
        "web/db.ts": "export class Api { get() {} }\nexport const api = new Api();\n",
        "web/use.ts": 'import { api } from "./db";\napi.get();\n',
    }
    assert CodeGraph(files).usages("db.py", "Client.query") == ([], [("use.py", 3)])
    assert CodeGraph(files).usages("web/db.ts", "Api.get") == ([], [("web/use.ts", 2)])


def test_names_defined_in_unusual_ways_are_not_broken_references():
    files = {
        "a.py": "def f():\n    global G\n    G = 1\n\nif (W := 1): pass\nmatch W:\n    case [M]: pass\n",
        "b.py": "from a import G, W, M\n",
        "a.d.ts": "export declare const D: number;\n",
        "b.ts": 'import { D } from "./a";\n',
    }
    assert CodeGraph(files).broken_references() == set()


# Files a linked repository could contain, by accident or not. Each of these
# once took from 20 seconds to forever.
STAR = {f"p/m{i}.py": "".join(f"from .m{j} import *\n" for j in range(12) if j != i) for i in range(12)}


@pytest.mark.parametrize("files", [
    {"a.py": "a" + ".a" * 100_000}, {"a.ts": "a" + ".a" * 100_000},
    {"a.py": "x = a" + " + a" * 50_000}, {"a.ts": "const x = a" + " + a" * 50_000},
    {"a.py": "x = " + "(" * 50_000}, {"a.ts": "x = " + "[" * 50_000},
    {"tsconfig.json": "/*" * 45_000, "a.ts": ""}, {"tsconfig.json": "[" * 90_000, "a.ts": ""},
    {**STAR, "p/__init__.py": "", "p/use.py": "from .m0 import nothing\nnothing()\n"},
], ids=["py-chain", "ts-chain", "py-sum", "ts-sum", "py-parens", "ts-brackets", "comments", "nested", "stars"])
def test_hostile_files_do_not_hang(files):
    start = time.process_time()
    graph = CodeGraph(files)
    graph.broken_references()
    for path in graph.facts:
        graph.importers(path)
    assert time.process_time() - start < 5


def test_deeply_nested_json_is_an_error_not_a_crash():
    assert syntax_error("a.json", "[" * 100_000)


def test_tsconfig_comments_and_commas_leave_strings_alone():
    from services.code_graph import _loose_json

    assert _loose_json('{"a": "x // y, ]", /* c */ "b": [1, 2,], // d\n}') == {"a": "x // y, ]", "b": [1, 2]}


# ─── through the workspace, as Claude uses it ─────────────────────────────────
def workspace(files):
    return Workspace(dict(files), {p: TreeEntry("x", "100644") for p in files})


def test_usages_and_outline_text():
    ws = workspace(PY)
    text = ws.usages("api/app/billing.py", "charge")
    assert "api/app/views.py:5 in view: bill(1)" in text and "HTTP" in text
    outline = ws.outline("api/app/billing.py")
    assert "5-6 function charge" in outline and "9-10 function Invoice.total" in outline
    assert "api/app/shortcuts.py" in outline
    with pytest.raises(WorkspaceError, match="did you mean Invoice.tax"):
        ws.usages("api/app/billing.py", "tax")
    with pytest.raises(WorkspaceError, match="no map"):
        workspace({"a.css": ""}).outline("a.css")


def test_problems_lists_only_what_the_edit_broke():
    files = {**PY, "api/app/old.py": "from app.billing import gone\n", "bad.py": "def (\n"}
    ws = workspace(files)
    assert ws.problems() == []
    ws.edit("bad.py", "def (", "def ((")  # already broken before
    ws.edit("api/app/billing.py", "def charge(n)", "\n\ndef invoice(n)")
    # Only where it broke: views.py imports the name through shortcuts.py, so
    # its import isn't listed, but its billing.charge() is.
    assert [(p.text.split(" uses")[0], p.certain) for p in ws.problems()] == [
        ("api/app/shortcuts.py:1", False), ("api/app/views.py:6", False)]
    ws.edit("api/app/billing.py", "def invoice(n)", "def charge(n)")
    assert ws.problems() == []


def test_uses_through_the_module_count_too():
    ws = workspace({
        "app/__init__.py": "", "app/sub.py": "x = 1\n",
        "app/access.py": "def check():\n    pass\n\ndef keep():\n    pass\n",
        "app/a.py": "from app import access\nimport app\n\naccess.check()\naccess.keep()\napp.sub.x\n",
        "web/lib.ts": "export function load() {}\n", "web/page.ts": "import * as lib from './lib'\nlib.load()\n",
    })
    ws.edit("app/access.py", "def check", "def verify")
    ws.edit("web/lib.ts", "load", "fetchAll")
    assert [p.text for p in ws.problems()] == [
        "app/a.py:4 uses 'check' from app/access.py, which doesn't have it",
        "web/page.ts:2 uses 'load' from web/lib.ts, which doesn't have it",
    ]


@pytest.mark.parametrize(("path", "source"), [
    ("a.py", "import config\ndef f(config): return config.gone\n"),
    ("a.py", "import config\ndef f(config: object = None): return config.gone\n"),
    ("a.py", "import config\nx = [config.gone for config in y]\n"),
    ("a.py", "import config\ndef f():\n    config = g()\n    return config.gone\n"),
    ("a.py", "import config\nwith g() as config:\n    config.gone\n"),
    ("a.py", "import config\nconfig.__file__\nconfig.__name__\n"),
    ("a.py", "import config\nconfig.gone = 1\nconfig.gone\n"),
    ("a.py", "import made\nmade.Anything\n"),
    ("a.ts", "import * as lib from './lib'\nfunction f(lib: any) { return lib.gone }\n"),
    ("a.ts", "import * as lib from './lib'\nys.map(lib => lib.gone)\n"),
    ("a.ts", "import * as lib from './lib'\nfor (const lib of libs) lib.gone\n"),
    ("a.ts", "import * as lib from './lib'\nfunction f() { const { lib } = g(); return lib.gone }\n"),
])
def test_a_name_reused_for_something_else_is_not_the_module(path, source):
    files = {"config.py": "x = 1\n", "made.py": "globals().update(f())\n", "lib.ts": "export const x = 1\n"}
    assert CodeGraph({**files, path: source}).broken_references() == set()


def test_new_import_of_a_missing_name_is_a_problem():
    ws = workspace(TS)
    ws.create("web/ui/New.ts", 'import { hidden } from "@/lib/money";\nhidden();\n')
    assert "'hidden'" in ws.problems()[0].text


# ─── locating ─────────────────────────────────────────────────────────────────
def test_suggestions_name_the_file_and_symbol_but_never_include_source():
    files = {**PY, **TS, "README.md": "charge charge charge invoice"}
    refs = code_locate.suggest(files, CodeGraph(files), "Fix invoice totals in billing")
    assert refs[0] == {"path": "api/app/billing.py", "lines": "9-10", "symbol": "Invoice.total"}
    assert all(set(r) == {"path", "lines", "symbol"} for r in refs)
    assert code_locate.suggest(files, CodeGraph(files), "the and for") == []


def test_tests_rank_below_the_code_they_test():
    files = {"src/login.py": "def login(): pass\n", "tests/test_login.py": "def test_login(): login()\n" * 3}
    assert code_locate.rank(files, CodeGraph(files), "login", 2)[0][0] == "src/login.py"


def test_exists_as():
    assert code_locate.exists_as(PY, "app/billing.py") == "api/app/billing.py"
    assert code_locate.exists_as(PY, "/api/app/billing.py") == "api/app/billing.py"
    assert code_locate.exists_as({"a/x.py": "", "b/x.py": ""}, "x.py") is None  # ambiguous
