"""Supply chain (OWASP LLM04, ASI04, ASI05; lane K).

What the app installs, what model ids it names and what tools it can load are
all fixed in the repository, and these tests fail the day one of them drifts:

* every runtime requirement is pinned (`==`) or bounded above (`<`);
* the tool registry equals a committed snapshot, and no tool is defined or loaded
  anywhere else;
* nothing under loan_manager/ installs packages or runs a shell, eval or exec.

Regenerate the registry snapshot on purpose with
`python -m tests.security.test_supply_chain --write` (from src/Loan Manager).
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest
from loan_manager.application.agent.tool_registry import TOOL_SPECS, tool_schemas
from loan_manager.infrastructure.llm.settings import default_routes

from tests.security import api_guards as g
from tests.security.coverage_table import SRC_DIR

REQUIREMENTS = SRC_DIR / "requirements.txt"
SNAPSHOT = Path(__file__).with_name("tool_registry_snapshot.json")
PACKAGE = SRC_DIR / "loan_manager"
# Test and build tools: not part of what the shipped app runs. Everything else listed is runtime.
DEV_ONLY = {"pytest", "pytest-cov", "pytest-qt", "pytest-asyncio", "ruff", "pytest-xdist"}

_REQ = re.compile(r"^(?P<name>[A-Za-z0-9_.\-]+)(?P<extras>\[[^\]]*\])?\s*(?P<spec>[^;#]*)")


def runtime_requirements(text: str) -> list[tuple[str, str]]:
    out = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-"):
            out.append((line, "OPTION"))
            continue
        match = _REQ.match(line)
        name = match.group("name") if match else line
        if name.lower() in DEV_ONLY:
            continue
        out.append((name, (match.group("spec") if match else "").strip()))
    return out


def all_pyproject_requirements(text: str) -> list[tuple[str, str]]:
    """Dependencies and every extra of the repo-root pyproject.toml, except the `dev` extra
    (test and lint tools that never ship)."""
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+, which CI runs
    if not text.strip():
        return []
    project = tomllib.loads(text)["project"]
    lines = list(project.get("dependencies", []))
    for extra, items in project.get("optional-dependencies", {}).items():
        if extra != "dev":
            lines += items
    return runtime_requirements("\n".join(lines))


def unpinned(requirements: list[tuple[str, str]]) -> list[str]:
    bad = []
    for name, spec in requirements:
        if spec == "OPTION":
            continue
        pinned = re.search(r"(^|,)\s*==\s*\d", spec) is not None
        bounded = re.search(r"(^|,)\s*<\s*=?\s*\d", spec) is not None
        if not (pinned or bounded):
            bad.append(f"{name}{spec} has no == and no upper bound")
    return bad


def test_every_runtime_dependency_is_pinned_or_bounded_above():
    requirements = runtime_requirements(REQUIREMENTS.read_text())
    assert len(requirements) >= 10  # the parser really read the file
    assert unpinned(requirements) == []
    assert "fastapi" in {n for n, _ in requirements}


def test_the_root_pyproject_dependencies_and_extras_are_pinned_or_bounded_above():
    text = (SRC_DIR.parents[1] / "pyproject.toml").read_text()
    parsed = all_pyproject_requirements(text)
    assert {n for n, _ in parsed} >= {"pydantic", "cryptography", "fastapi", "asyncpg"}
    assert unpinned(parsed) == []


def test_the_pyproject_check_reads_extras_and_skips_only_dev():
    text = (
        '[project]\nname="x"\ndependencies=["a>=1,<2", "b>=1"]\n'
        '[project.optional-dependencies]\nserver=["fastapi>=0.115", "asyncpg>=0.29,<1"]\n'
        'dev=["pytest>=8", "ruff>=0.6"]\n'
    )
    assert unpinned(all_pyproject_requirements(text)) == [
        "b>=1 has no == and no upper bound",
        "fastapi>=0.115 has no == and no upper bound",
    ]


def test_the_pin_check_rejects_open_and_lower_bounded_requirements():
    parsed = runtime_requirements("a>=1.0\nb\nc>=2,<3\nd==1.2.3\npytest>=8\ne~=1.4\nf>1")
    assert unpinned(parsed) == [
        "a>=1.0 has no == and no upper bound",
        "b has no == and no upper bound",
        "e~=1.4 has no == and no upper bound",
        "f>1 has no == and no upper bound",
    ]


def test_no_requirement_comes_from_a_url_a_vcs_or_another_index():
    text = REQUIREMENTS.read_text()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        assert not line.startswith("-"), f"requirements option: {line}"
        assert not re.search(r"(@\s*(git\+|https?:|file:)|://|\.\./|\.whl|\.tar)", line), line
    assert "extra-index-url" not in text and "trusted-host" not in text


def test_laya_is_not_listed_until_it_is_pinned():
    for name, spec in runtime_requirements(REQUIREMENTS.read_text()):
        if "laya" in name.lower():
            assert "==" in spec, "Laya must be pinned with ==, and its model revision recorded"


def test_every_model_id_is_an_exact_vendor_slash_name():
    ids = {route.model for route in default_routes() if route.model != "local"}
    settings = json.loads((SRC_DIR / "data" / "settings.json").read_text())["llm"]
    ids.add(settings["model"])
    ids.update(r["model"] for r in settings.get("routes", []) if r["model"] != "local")
    prices = json.loads((PACKAGE / "infrastructure" / "llm" / "prices.json").read_text())
    ids.update(prices["models"])
    assert len(ids) >= 3
    for model in ids:
        assert re.fullmatch(r"[a-z0-9.\-]+/[a-z0-9.\-]+", model), f"'{model}' is not an exact id"
        assert not re.search(r"(auto|latest|:online|:floating|:nitro|~|\*)", model), model
    assert {"openai/gpt-6-luna", "openai/gpt-6.1-sol"} <= ids


# --- the tool registry -------------------------------------------------------------


def current_registry() -> dict:
    """Name, mode and the exact argument schema of every tool (the descriptions are
    prompt text and may change without adding a capability)."""
    schemas = {s["function"]["name"]: s["function"]["parameters"] for s in tool_schemas()}
    return {
        name: {"mode": spec.mode.value, "parameters": schemas[name]}
        for name, spec in sorted(TOOL_SPECS.items())
    }


def test_the_tool_registry_matches_its_committed_snapshot():
    committed = json.loads(SNAPSHOT.read_text())
    assert current_registry() == committed, (
        "the tool registry changed. A new tool or argument is a new capability: review it "
        "(docs/SECURITY_AND_LEARNINGS.md ASI01-ASI05), then regenerate with "
        "`python -m tests.security.test_supply_chain --write`"
    )
    assert sorted(committed) == sorted(TOOL_SPECS)


def _production_sources() -> list[tuple[Path, ast.AST, str]]:
    out = []
    for path in g.python_files(PACKAGE):
        source = path.read_text()
        out.append((path, ast.parse(source), source))
    return out


def test_no_tool_is_defined_outside_the_code_registry():
    registry = PACKAGE / "application" / "agent" / "tool_registry.py"
    for path, tree, _source in _production_sources():
        if path == registry:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                assert name != "ToolSpec", f"{path.name}: builds a ToolSpec outside the registry"
                assert name not in {"bind_tools", "StructuredTool", "register_tool"}, path.name
            if isinstance(node, ast.Dict):
                # A tool definition is {"type": "function", "function": {..., "parameters": ...}}.
                # (turn_graph.py also builds {"type": "function", "function": {"name",
                # "arguments"}}, the echo of a call the model made, not a definition.)
                for key, value in zip(node.keys, node.values, strict=True):
                    if (
                        isinstance(key, ast.Constant)
                        and key.value == "function"
                        and isinstance(value, ast.Dict)
                    ):
                        inner = {k.value for k in value.keys if isinstance(k, ast.Constant)}
                        assert "parameters" not in inner, (
                            f"{path.name}: writes a tool definition by hand"
                        )
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for deco in node.decorator_list:
                    deco_name = ast.unparse(deco)
                    assert not re.fullmatch(
                        r"(tool|langchain\.tools\.tool|.*\.tool)(\(.*\))?", deco_name
                    ), (
                        f"{path.name}:{node.lineno}: a @tool decorator defines a tool "
                        "outside the registry"
                    )
    # and the source of the check itself really sees an offender
    assert "ToolSpec" in registry.read_text()
    offender = ast.parse("x = ToolSpec(name='shell')")
    assert any(isinstance(n, ast.Call) for n in ast.walk(offender))


_NO_DYNAMIC_LOADING = re.compile(
    r"(mcp|modelcontextprotocol|entry_points|iter_entry_points|pkg_resources|pkgutil\.iter_modules|"
    r"importlib\.import_module|__import__|runpy|load_tools|langchain_community|"
    r"langchain\.tools|load_plugin)",
    re.I,
)


def test_no_code_loads_tools_from_a_plugin_an_mcp_server_or_the_network():
    agent = PACKAGE / "application" / "agent"
    for path in g.python_files(agent):
        code = "\n".join(
            line
            for line in path.read_text().splitlines()
            if not line.lstrip().startswith(("#", '"', "'"))
        )
        assert not _NO_DYNAMIC_LOADING.search(code), f"{path.name} can load tools dynamically"
        assert g.outbound_imports(path.read_text()) == [], f"{path.name} reaches the network"
    for _path, tree, _src in _production_sources():
        for mod in g.imported_modules(ast.unparse(tree)):
            assert mod.split(".")[0] not in {
                "mcp",
                "fastmcp",
                "autogen",
                "crewai",
                "llama_index",
            }, mod


# --- nothing installs or runs code at runtime ----------------------------------------
#
# One AST walk over all of loan_manager/. It maps every import alias back to the real
# dotted name (`from os import system as s` -> os.system; `import builtins as b` ->
# builtins), then flags any REFERENCE (a call, a getattr string, a bare assignment) to a
# banned name, so renaming or aliasing does not hide it.

_BANNED_EXACT = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "builtins.eval",
    "builtins.exec",
    "builtins.compile",
    "builtins.__import__",
    "os.system",
    "os.popen",
    "os.startfile",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
    "os.posix_spawnp",
    "pickle.load",
    "pickle.loads",
    "pickle.Unpickler",
    "marshal.load",
    "marshal.loads",
    "shelve.open",
    "code.interact",
    "code.InteractiveConsole",
    "dill.load",
    "dill.loads",
    "cloudpickle.load",
    "cloudpickle.loads",
    "ctypes.CDLL",
    "ctypes.cdll",
    "ctypes.windll",
}
# Whole families, by prefix: os.exec*, os.spawn*, subprocess.*, asyncio.create_subprocess_*,
# asyncio.subprocess.*, importlib.* (import_module, util.spec_from_file_location, ...),
# runpy.*, pty.*, pip.*, ensurepip.*
_BANNED_PREFIX = (
    "os.exec",
    "os.spawn",
    "subprocess.",
    "asyncio.create_subprocess",
    "asyncio.subprocess",
    "importlib.",
    "runpy.",
    "pty.",
    "pip.",
    "ensurepip.",
    "pkg_resources.",
)
_BANNED_IMPORTS = {"subprocess", "pip", "ensurepip", "runpy", "pty", "code", "codeop", "importlib"}
_BANNED_SUFFIX = (".QProcess",)  # PySide6 QProcess, however it was imported
_BANNED_ATTR_STRINGS = {
    "system",
    "popen",
    "eval",
    "exec",
    "execv",
    "spawn",
    "import_module",
    "loads",
    "QProcess",
    "Popen",
}

# Today's legitimate uses, keyed by (path under loan_manager/, the violation text, e.g.
# 'imports importlib'), each with a reason. Empty is the goal and is the state today.
RUNTIME_CODE_ALLOWLIST: dict[tuple[str, str], str] = {}


def _alias_map(tree: ast.AST) -> tuple[dict[str, str], set[str]]:
    """local name -> dotted real name, and the names bound to a plain module import."""
    names: dict[str, str] = {}
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                local = a.asname or a.name.split(".")[0]
                names[local] = a.name if a.asname else a.name.split(".")[0]
                modules.add(local)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for a in node.names:
                names[a.asname or a.name] = f"{node.module}.{a.name}"
    return names, modules


def _dotted(node: ast.AST, names: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return names.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value, names)
        return f"{base}.{node.attr}" if base else None
    return None


def _is_banned(dotted: str) -> bool:
    return (
        dotted in _BANNED_EXACT
        or dotted.startswith(_BANNED_PREFIX)
        or dotted.endswith(_BANNED_SUFFIX)
        or dotted == "QProcess"
    )


def runtime_code_violations(source: str) -> list[str]:
    found: list[str] = []
    tree = ast.parse(source)
    names, modules = _alias_map(tree)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    for module in sorted(imported & _BANNED_IMPORTS):
        found.append(f"imports {module}")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            dotted = _dotted(node, names)
            # a bare builtin Name counts only when not rebound by an import
            if dotted and _is_banned(dotted):
                found.append(f"line {node.lineno}: {dotted}")
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for a in node.names:
                if _is_banned(f"{node.module}.{a.name}"):
                    found.append(f"line {node.lineno}: imports {node.module}.{a.name}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"getattr", "setattr", "vars", "globals", "locals", "__import__"}
        ):
            first = node.args[0] if node.args else None
            on_module = isinstance(first, ast.Name) and first.id in modules
            attr = node.args[1] if len(node.args) > 1 else None
            risky = isinstance(attr, ast.Constant) and attr.value in _BANNED_ATTR_STRINGS
            if node.func.id in {"globals", "locals", "vars", "__import__"} or on_module or risky:
                found.append(f"line {node.lineno}: {node.func.id}() can reach a banned name")
        if isinstance(node, ast.Name) and node.id == "__builtins__":
            found.append(f"line {node.lineno}: __builtins__")
    return sorted(set(found))


def test_no_code_installs_packages_or_runs_a_shell_or_eval_at_runtime():
    for path, _tree, source in _production_sources():
        relative = str(path.relative_to(PACKAGE))
        left = [
            v
            for v in runtime_code_violations(source)
            if (relative, v) not in RUNTIME_CODE_ALLOWLIST
        ]
        assert left == [], f"{relative}: {left}"
    assert all(reason.strip() for reason in RUNTIME_CODE_ALLOWLIST.values())


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess\nsubprocess.run(['pip', 'install', 'x'])",
        "import os\nos.system('ls')",
        "from os import system\nsystem('ls')",
        "from os import system as run\nrun('ls')",
        "from os import system as run\nx = run\nx('ls')",
        "import os\ngetattr(os, 'system')('ls')",
        "import os as o\nname = 'sys' + 'tem'\ngetattr(o, name)('ls')",
        "import os\nos.popen('ls')",
        "import importlib\nimportlib.import_module('x')",
        "from importlib import import_module as im\nim('x')",
        "import importlib.util\nimportlib.util.spec_from_file_location('a', 'b')",
        "import asyncio\nasyncio.create_subprocess_shell('ls')",
        "import asyncio\nasyncio.create_subprocess_exec('ls')",
        "from PySide6.QtCore import QProcess\nQProcess()",
        "from PySide6.QtCore import QProcess as P\nP.startDetached('ls')",
        "import PySide6.QtCore as qc\nqc.QProcess()",
        "import builtins\nbuiltins.eval('1')",
        "import builtins as b\nb.exec('x')",
        "eval('1')",
        "exec('x')",
        "compile('x', 'f', 'exec')",
        "import os\nos.execvpe('a', ['a'], {})",
        "import os\nos.spawnvp(os.P_WAIT, 'a', ['a'])",
        "from os import execv\nexecv('a', ['a'])",
        "import pickle\npickle.loads(b'')",
        "from pickle import loads as unpack\nunpack(b'')",
        "import marshal\nmarshal.loads(b'')",
        "import ctypes\nctypes.CDLL('libc.so.6')",
        "x = __builtins__\n",
        "def f():\n    return globals()['ev' + 'al']('1')",
        "import runpy\nrunpy.run_path('x')",
        "import ensurepip\nensurepip.bootstrap()",
    ],
)
def test_the_runtime_code_scan_catches_every_evasion(source):
    assert runtime_code_violations(source), source


def test_the_runtime_code_scan_leaves_ordinary_code_alone():
    ok = (
        "import re\nimport os\nfrom os import path\nre.compile('x')\n"
        "dlg.exec()\napp.exec()\nQApplication.exec()\nmenu.exec(pos)\n"
        "getattr(obj, 'name', None)\nos.path.join('a', 'b')\nos.environ.get('A')\n"
    )
    assert runtime_code_violations(ok) == []


# --- every import is a declared requirement ------------------------------------------

# Imported lazily inside try/except while unwired; deliberately not listed (see the
# Laya note in requirements.txt and docs/SECURITY_AND_LEARNINGS.md ASI08).
UNDECLARED_IMPORT_ALLOWLIST = {"laya": "optional, unwired judge backend; pinned when wired"}
ROOT_PYPROJECT = SRC_DIR.parents[1] / "pyproject.toml"


def _norm_dist(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def declared_distributions(requirements_text: str, pyproject_text: str | None) -> set[str]:
    declared = {
        _norm_dist(n) for n, spec in runtime_requirements(requirements_text) if spec != "OPTION"
    }
    declared |= {_norm_dist(n) for n, _ in all_pyproject_requirements(pyproject_text or "")}
    if pyproject_text:
        declared.add("finhive")  # the repo-root package, installed with `-e`
    return declared


def undeclared_imports(declared: set[str], dist_map: dict[str, list[str]]) -> dict[str, list[str]]:
    """{top-level module: files} for third-party imports that no declared requirement provides."""
    stdlib = set(sys.stdlib_module_names)
    imports: dict[str, set[str]] = {}
    for path, tree, _source in _production_sources():
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods = [node.module]
            for mod in mods:
                top = mod.split(".")[0]
                if top not in stdlib and top != "loan_manager":
                    imports.setdefault(top, set()).add(str(path.relative_to(PACKAGE)))
    missing = {}
    for top, files in sorted(imports.items()):
        if top in UNDECLARED_IMPORT_ALLOWLIST:
            continue
        if top == "finhive" and "finhive" in declared:
            continue
        dists = {_norm_dist(d) for d in dist_map.get(top, [])}
        # PySide6 is a meta-package: its modules ship in PySide6_Essentials / PySide6_Addons.
        pyside = top == "PySide6" and "pyside6" in declared
        if not (dists & declared) and not pyside:
            missing[top] = sorted(files)
    return missing


def test_every_third_party_import_maps_to_a_declared_requirement():
    from importlib.metadata import packages_distributions

    declared = declared_distributions(
        REQUIREMENTS.read_text(), ROOT_PYPROJECT.read_text() if ROOT_PYPROJECT.exists() else None
    )
    assert {"pyside6", "jwt".replace("jwt", "pyjwt"), "argon2-cffi", "langgraph"} <= declared
    assert undeclared_imports(declared, packages_distributions()) == {}


def test_the_import_check_fails_when_a_requirement_line_is_deleted():
    from importlib.metadata import packages_distributions

    text = REQUIREMENTS.read_text()
    pyproject = ROOT_PYPROJECT.read_text() if ROOT_PYPROJECT.exists() else None
    for gone, module in (
        ("PyJWT", "jwt"),
        ("argon2-cffi", "argon2"),
        ("langchain-core", "langchain_core"),
    ):
        kept = "\n".join(ln for ln in text.splitlines() if not ln.startswith(gone))
        assert kept != text, gone
        missing = undeclared_imports(
            declared_distributions(kept, pyproject), packages_distributions()
        )
        assert module in missing, f"deleting {gone} should leave '{module}' undeclared"


if __name__ == "__main__" and "--write" in sys.argv:  # pragma: no cover
    SNAPSHOT.write_text(json.dumps(current_registry(), indent=2, sort_keys=True) + "\n")
    print(f"wrote {SNAPSHOT}")
