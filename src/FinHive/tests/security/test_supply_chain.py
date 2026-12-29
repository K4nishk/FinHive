"""Supply chain (OWASP LLM04, ASI04, ASI05; lane K).

What the app installs, what model ids it names and what tools it can load are
all fixed in the repository, and these tests fail the day one of them drifts:

* every runtime requirement is pinned (`==`) or bounded above (`<`);
* the tool registry equals a committed snapshot, and no tool is defined or loaded
  anywhere else;
* nothing under finhive_app/ installs packages or runs a shell, eval or exec.

Regenerate the registry snapshot on purpose with
`python -m tests.security.test_supply_chain --write` (from src/FinHive).
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest
import yaml  # pyyaml is listed in requirements.txt (the tests parse ci.yml and dependabot.yml)
from finhive_app.application.agent.tool_registry import TOOL_SPECS, tool_schemas
from finhive_app.infrastructure.llm.settings import default_routes

from tests.security import api_guards as g
from tests.security.coverage_table import SRC_DIR

REQUIREMENTS = SRC_DIR / "requirements.txt"
SNAPSHOT = Path(__file__).with_name("tool_registry_snapshot.json")
PACKAGE = SRC_DIR / "finhive_app"
# Test and build tools: not part of what the shipped app runs. Everything else listed is runtime.
DEV_ONLY = {
    "pytest",
    "pytest-cov",
    "pytest-asyncio",
    "ruff",
    "pytest-xdist",
    "anyio",
    "pyyaml",
}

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
# One AST walk over all of finhive_app/. It maps every import alias back to the real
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

# Today's legitimate uses, keyed by (path under finhive_app/, the violation text, e.g.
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
                if top not in stdlib and top != "finhive_app":
                    imports.setdefault(top, set()).add(str(path.relative_to(PACKAGE)))
    missing = {}
    for top, files in sorted(imports.items()):
        if top in UNDECLARED_IMPORT_ALLOWLIST:
            continue
        if top == "finhive" and "finhive" in declared:
            continue
        dists = {_norm_dist(d) for d in dist_map.get(top, [])}
        if not dists & declared:
            missing[top] = sorted(files)
    return missing


def test_every_third_party_import_maps_to_a_declared_requirement():
    from importlib.metadata import packages_distributions

    declared = declared_distributions(
        REQUIREMENTS.read_text(), ROOT_PYPROJECT.read_text() if ROOT_PYPROJECT.exists() else None
    )
    assert {"pyjwt", "argon2-cffi", "langgraph"} <= declared
    assert undeclared_imports(declared, packages_distributions()) == {}


TESTS_DIR = SRC_DIR / "tests"


def _listed_names(text: str) -> set[str]:
    """Every distribution name a requirements file lists, test tools included (unlike
    `runtime_requirements`, which leaves DEV_ONLY out)."""
    names = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        match = _REQ.match(line) if line and not line.startswith("-") else None
        if match:
            names.add(_norm_dist(match.group("name")))
    return names


def test_every_third_party_import_in_the_tests_is_a_listed_requirement():
    """A test that imports a package only some other package happens to pull in breaks at
    collection when that package drops it (review N8 of lane W-SEC: `yaml`, `anyio`). The
    desktop job installs requirements.txt and the repo root with `-e`, nothing else."""
    from importlib.metadata import packages_distributions

    listed = _listed_names(REQUIREMENTS.read_text()) | {"finhive"}
    dist_map = packages_distributions()
    stdlib = set(sys.stdlib_module_names)
    missing: dict[str, str] = {}
    for path in sorted(TESTS_DIR.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods = [node.module]
            else:
                continue
            for top in {m.split(".")[0] for m in mods}:
                if top in stdlib or top in {"tests", "finhive_app", "finhive", "conftest"}:
                    continue
                dists = {_norm_dist(d) for d in dist_map.get(top, [top])}
                if not dists & listed:
                    missing.setdefault(top, str(path.relative_to(TESTS_DIR)))
    assert missing == {}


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


# --- known vulnerabilities and automatic updates (OWASP Top 10:2025 A03; wave 4b, lane W-SEC) ----
#
# CI scans for known vulnerabilities (`npm audit`, `pip-audit`) and Dependabot opens the update
# pull requests. Both are files in the repository, and these tests fail the day one is removed.

REPO_ROOT = SRC_DIR.parents[1]
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
DEPENDABOT = REPO_ROOT / ".github" / "dependabot.yml"
PIP_AUDIT_PIN = re.compile(r"pip install\s+\"?pip-audit==\d+(\.\d+)+\"?")
MIN_IGNORE_REASON = 20  # characters of the comment above an ignore


def _runs(workflow: dict, job: str) -> list[str]:
    return [str(step.get("run", "")) for step in workflow["jobs"][job]["steps"]]


def unreasoned_ignores(run: str) -> list[str]:
    """Lines of a `run` block that ignore a vulnerability without a written reason: an ignore
    is allowed only with a comment on the line above it."""
    lines = run.splitlines()
    bad = []
    for i, line in enumerate(lines):
        if "--ignore-vuln" in line or "--ignore " in line:
            above = lines[i - 1].strip() if i else ""
            if not (above.startswith("#") and len(above.lstrip("# ")) >= MIN_IGNORE_REASON):
                bad.append(line.strip())
    return bad


# Ways to make an audit command pass whatever it finds: `|| true`, `|| :`, `; true`, `|| exit 0`.
AUDIT_LOOSENERS = re.compile(
    r"\|\|\s*(true|:|exit\s+0|echo\b)|;\s*(true|:)\s*$|\bset\s+\+e\b", re.M
)


def _cannot_fail_problems(label: str, steps: list[dict], markers: tuple[str, ...]) -> list[str]:
    """Audit steps that can pass whatever they find: `continue-on-error`, an `if`, or a command
    ending in `|| true` and its kin (review N3 of lane W-SEC)."""
    problems = []
    for step in steps:
        run = str(step.get("run", ""))
        if not any(marker in run for marker in markers):
            continue
        if step.get("continue-on-error"):
            problems.append(f"{label}: an audit step has continue-on-error")
        if "if" in step:
            problems.append(f"{label}: an audit step has an `if`, so it may not run")
        if AUDIT_LOOSENERS.search(run):
            problems.append(f"{label}: an audit command cannot fail the build (`|| true` or alike)")
    return problems


def ci_audit_problems(workflow: dict) -> list[str]:
    problems = []
    audit_job_def = workflow["jobs"].get("dependency-audit", {})
    if audit_job_def.get("continue-on-error"):
        problems.append("dependency-audit job: continue-on-error is set")
    if "if" in audit_job_def:
        problems.append("dependency-audit job: an `if` may switch the job off")
    problems += _cannot_fail_problems(
        "dependency-audit", audit_job_def.get("steps", []), ("pip-audit",)
    )
    problems += _cannot_fail_problems(
        "web", workflow["jobs"].get("web", {}).get("steps", []), ("npm audit",)
    )
    # Its own job: `pip-audit -r` installs the desktop requirements, too slow for fast-gates.
    audit_job = _runs(workflow, "dependency-audit")
    pip_lines = [ln.strip() for run in audit_job for ln in run.splitlines() if "pip-audit" in ln]
    if not any(PIP_AUDIT_PIN.search(ln) for ln in pip_lines):
        problems.append("dependency-audit: pip-audit is not installed at a pinned version (==)")
    commands = [ln for ln in pip_lines if ln.startswith("pip-audit")]
    if not any("-r" not in ln.split() for ln in commands):
        problems.append("dependency-audit: no pip-audit of the installed dependencies (pyproject)")
    if not any("-r" in ln.split() and "src/FinHive/requirements.txt" in ln for ln in commands):
        problems.append("dependency-audit: no pip-audit of src/FinHive/requirements.txt")
    for run in audit_job:
        problems += [
            f"dependency-audit: an ignore with no written reason: {x}"
            for x in unreasoned_ignores(run)
        ]
    web = [run.strip() for run in _runs(workflow, "web")]
    audit = "npm audit --audit-level=high"
    if audit not in web:
        problems.append(f"web: no step runs `{audit}`")
    elif "npm ci" in web and web.index(audit) < web.index("npm ci"):
        problems.append("web: `npm audit` runs before `npm ci`")
    for run in web:
        problems += [f"web: an ignore with no written reason: {x}" for x in unreasoned_ignores(run)]
    return problems


def _ci() -> dict:
    return yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))


def test_ci_scans_the_npm_and_python_dependencies_for_known_vulnerabilities():
    assert ci_audit_problems(_ci()) == []


def test_the_ci_audit_check_fails_when_a_step_is_removed_or_loosened():
    def without(job: str, needle: str) -> dict:
        workflow = _ci()
        steps = workflow["jobs"][job]["steps"]
        kept = [s for s in steps if needle not in str(s.get("run", ""))]
        assert len(kept) == len(steps) - 1, needle
        workflow["jobs"][job]["steps"] = kept
        return workflow

    assert ci_audit_problems(without("web", "npm audit")) == [
        "web: no step runs `npm audit --audit-level=high`"
    ]
    assert ci_audit_problems(without("dependency-audit", "pip-audit")) == [
        "dependency-audit: pip-audit is not installed at a pinned version (==)",
        "dependency-audit: no pip-audit of the installed dependencies (pyproject)",
        "dependency-audit: no pip-audit of src/FinHive/requirements.txt",
    ]
    loose = _ci()
    for step in loose["jobs"]["web"]["steps"]:
        if "npm audit" in str(step.get("run", "")):
            step["run"] = "npm audit --audit-level=critical"
    assert ci_audit_problems(loose) == ["web: no step runs `npm audit --audit-level=high`"]
    unpinned_pip = _ci()
    for step in unpinned_pip["jobs"]["dependency-audit"]["steps"]:
        step["run"] = str(step.get("run", "")).replace("pip-audit==", "pip-audit>=")
    assert any("not installed at a pinned version" in p for p in ci_audit_problems(unpinned_pip))


def _step_with(workflow: dict, job: str, needle: str) -> dict:
    return next(s for s in workflow["jobs"][job]["steps"] if needle in str(s.get("run", "")))


@pytest.mark.parametrize(
    ("job", "needle", "change"),
    [
        ("dependency-audit", "pip-audit==", lambda s: s.update(run=s["run"] + "\nexit 0 || true")),
        (
            "dependency-audit",
            "pip-audit==",
            lambda s: s.update(run=s["run"].replace("pip-audit --skip-editable", "pip-audit || :")),
        ),
        (
            "dependency-audit",
            "pip-audit==",
            lambda s: s.update(
                run=s["run"].replace("pip-audit --skip-editable", "pip-audit --skip-editable; true")
            ),
        ),
        ("dependency-audit", "pip-audit==", lambda s: s.update({"continue-on-error": True})),
        ("dependency-audit", "pip-audit==", lambda s: s.update({"if": "false"})),
        ("web", "npm audit", lambda s: s.update({"continue-on-error": True})),
        ("web", "npm audit", lambda s: s.update({"if": "github.event_name == 'push'"})),
        ("web", "npm audit", lambda s: s.update(run=s["run"] + " || echo ignored")),
    ],
)
def test_the_ci_audit_check_fails_when_a_step_cannot_fail_the_build(job, needle, change):
    workflow = _ci()
    assert ci_audit_problems(workflow) == []
    change(_step_with(workflow, job, needle))
    assert ci_audit_problems(workflow) != []


@pytest.mark.parametrize(
    "change",
    [{"if": "false"}, {"continue-on-error": True}, {"if": "github.ref == 'refs/heads/x'"}],
)
def test_the_ci_audit_check_fails_when_the_audit_job_is_switched_off(change):
    workflow = _ci()
    workflow["jobs"]["dependency-audit"].update(change)
    assert any("dependency-audit job" in p for p in ci_audit_problems(workflow))


def test_an_ignored_vulnerability_needs_a_written_reason_above_it():
    assert unreasoned_ignores("pip-audit --ignore-vuln PYSEC-1") == [
        "pip-audit --ignore-vuln PYSEC-1"
    ]
    assert unreasoned_ignores("# todo\npip-audit --ignore-vuln PYSEC-1") != []
    reasoned = "# not reachable: we never call the vulnerable parser\npip-audit --ignore-vuln X-1"
    assert unreasoned_ignores(reasoned) == []
    assert unreasoned_ignores("pip-audit -r requirements.txt") == []


# OWASP Top 10:2025 A03 and A08 (release check, 2026-12-16): the workflows' GITHUB_TOKEN can only
# read. A workflow with no `permissions` key gets the repository's default token, which may
# write code, releases and packages: one poisoned action or dependency in any job could then
# push to the repository.
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
READ_ONLY = {"read", "none"}


def token_permission_problems(name: str, workflow: dict) -> list[str]:
    """What lets a workflow's token write: no top-level `permissions` mapping, a shorthand
    (`write-all`, `read-all`), or a `write` scope at the top or in a job."""
    problems = []
    top = workflow.get("permissions")
    if not isinstance(top, dict):
        problems.append(f"{name}: no top-level permissions mapping (the token gets the default)")
    places = [("top level", top if isinstance(top, dict) else {})]
    for job_name, job in (workflow.get("jobs") or {}).items():
        perms = job.get("permissions")
        if perms is None:
            continue
        if not isinstance(perms, dict):
            problems.append(f"{name}: job {job_name} sets permissions to {perms!r}")
            continue
        places.append((f"job {job_name}", perms))
    for where, perms in places:
        for scope, level in perms.items():
            if level not in READ_ONLY:
                problems.append(f"{name}: {where} gives {scope} {level!r}")
    return problems


def _workflows() -> dict[str, dict]:
    return {
        path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted(WORKFLOWS.glob("*.yml"))
    }


def test_every_workflow_gives_its_token_read_only_permissions():
    workflows = _workflows()
    assert {"ci.yml", "desktop-nightly.yml"} <= set(workflows)
    problems = [p for name, wf in workflows.items() for p in token_permission_problems(name, wf)]
    assert problems == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda wf: wf.pop("permissions"), "no top-level permissions mapping"),
        (lambda wf: wf.update(permissions="write-all"), "no top-level permissions mapping"),
        (lambda wf: wf["permissions"].update(contents="write"), "top level gives contents"),
        (
            lambda wf: wf["jobs"]["web"].update(permissions={"packages": "write"}),
            "job web gives packages",
        ),
        (lambda wf: wf["jobs"]["web"].update(permissions="write-all"), "job web sets permissions"),
    ],
    ids=["no-key", "write-all", "top-write", "job-write", "job-write-all"],
)
def test_the_token_permission_check_fails_when_a_workflow_can_write(change, expected):
    workflow = _workflows()["ci.yml"]
    assert token_permission_problems("ci.yml", workflow) == []
    change(workflow)
    problems = token_permission_problems("ci.yml", workflow)
    assert len(problems) == 1 and expected in problems[0], problems


# OWASP Top 10:2025 A03 (release check, 2026-12-16): `npm ci` never runs a dependency's install
# script. That script is how a poisoned npm package runs code on the machine that installs it
# (the Shai-Hulud worm, 2025), here the owner's Mac and CI. A package that newly wants one fails
# this check, so a person reviews it before the list below grows.
def test_an_action_that_is_not_githubs_own_is_pinned_to_a_commit():
    """A tag can be moved to other code. `actions/*` is GitHub's, which runs the job anyway."""
    used = [
        step["uses"]
        for workflow in _workflows().values()
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "uses" in step and not step["uses"].startswith("actions/")
    ]
    assert used
    assert [u for u in used if not re.search(r"@[0-9a-f]{40}$", u)] == []


WEB = REPO_ROOT / "web"
# Reviewed packages whose install step is skipped: fsevents (macOS, a dev dependency of the
# watcher) ships its built `fsevents.node`, so it works without its node-gyp build.
REVIEWED_INSTALL_SCRIPTS = {"fsevents"}


def npmrc_settings(text: str) -> dict[str, str]:
    settings = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].split(";", 1)[0].strip()
        if "=" in line:
            key, value = line.split("=", 1)
            settings[key.strip()] = value.strip()
    return settings


def packages_with_install_scripts(lock: dict) -> set[str]:
    return {
        path.rsplit("node_modules/", 1)[-1]
        for path, meta in lock.get("packages", {}).items()
        if path and meta.get("hasInstallScript")
    }


def test_npm_never_runs_a_dependencys_install_script():
    npmrc = WEB / ".npmrc"
    settings = npmrc_settings(npmrc.read_text(encoding="utf-8") if npmrc.exists() else "")
    assert settings.get("ignore-scripts") == "true"
    lock = json.loads((WEB / "package-lock.json").read_text(encoding="utf-8"))
    assert packages_with_install_scripts(lock) <= REVIEWED_INSTALL_SCRIPTS


def test_a_new_package_with_an_install_script_is_found():
    lock = json.loads((WEB / "package-lock.json").read_text(encoding="utf-8"))
    lock["packages"]["node_modules/evil-worm"] = {"version": "1.0.0", "hasInstallScript": True}
    assert packages_with_install_scripts(lock) - REVIEWED_INSTALL_SCRIPTS == {"evil-worm"}
    assert npmrc_settings("# note\nignore-scripts = false\n") == {"ignore-scripts": "false"}


EXPECTED_UPDATES = {  # ecosystem -> the folders Dependabot must watch
    "npm": {"/web"},
    "pip": {"/", "/src/FinHive"},
    "github-actions": {"/"},
}


def dependabot_problems(config: dict) -> list[str]:
    """Everything wrong with a parsed `.github/dependabot.yml`: the three ecosystems and four
    folders, weekly, target branch development, at most 5 open pull requests per ecosystem, and
    one group holding the minor and patch updates."""
    problems = []
    if config.get("version") != 2:
        problems.append("version is not 2")
    seen: dict[str, set[str]] = {}
    for entry in config.get("updates", []):
        eco = entry.get("package-ecosystem", "?")
        folders = set(entry.get("directories", [])) | (
            {entry["directory"]} if "directory" in entry else set()
        )
        seen.setdefault(eco, set()).update(folders)
        if entry.get("schedule", {}).get("interval") != "weekly":
            problems.append(f"{eco}: the schedule is not weekly")
        if entry.get("target-branch") != "development":
            problems.append(f"{eco}: the target branch is not development")
        limit = entry.get("open-pull-requests-limit")
        if not isinstance(limit, int) or not 1 <= limit <= 5:
            problems.append(f"{eco}: open-pull-requests-limit is not 5 or fewer")
        grouped = [
            g_
            for g_ in (entry.get("groups") or {}).values()
            if {"minor", "patch"} <= set(g_.get("update-types", []))
            and "major" not in g_.get("update-types", [])
        ]
        if not grouped:
            problems.append(f"{eco}: no group holds the minor and patch updates")
    for eco, folders in EXPECTED_UPDATES.items():
        if eco not in seen:
            problems.append(f"{eco}: not covered")
            continue
        for folder in sorted(folders - seen[eco]):
            problems.append(f"{eco}: the folder {folder} is not covered")
    for eco in sorted(set(seen) - set(EXPECTED_UPDATES)):
        problems.append(f"{eco}: an ecosystem this check does not know")
    return problems


def _dependabot() -> dict:
    return yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))


def test_dependabot_covers_npm_pip_and_github_actions_in_the_four_folders():
    config = _dependabot()
    assert dependabot_problems(config) == []
    folders = {
        (e["package-ecosystem"], d)
        for e in config["updates"]
        for d in {*e.get("directories", []), *([e["directory"]] if "directory" in e else [])}
    }
    assert folders == {
        ("npm", "/web"),
        ("pip", "/"),
        ("pip", "/src/FinHive"),
        ("github-actions", "/"),
    }


def test_the_dependabot_check_fails_when_an_entry_or_a_setting_goes():
    def mutated(change) -> list[str]:
        config = _dependabot()
        change(config)
        return dependabot_problems(config)

    def drop_npm(c):
        c["updates"] = [u for u in c["updates"] if u["package-ecosystem"] != "npm"]

    def drop_actions(c):
        c["updates"] = [u for u in c["updates"] if u["package-ecosystem"] != "github-actions"]

    def drop_desktop_folder(c):
        pip = next(u for u in c["updates"] if u["package-ecosystem"] == "pip")
        pip["directories"] = ["/"]

    def drop_root_folder(c):
        pip = next(u for u in c["updates"] if u["package-ecosystem"] == "pip")
        pip["directories"] = ["/src/FinHive"]

    def daily(c):
        c["updates"][0]["schedule"]["interval"] = "daily"

    def main_branch(c):
        c["updates"][0]["target-branch"] = "main"

    def ten_prs(c):
        c["updates"][0]["open-pull-requests-limit"] = 10

    def no_group(c):
        del c["updates"][0]["groups"]

    def major_in_group(c):
        c["updates"][0]["groups"]["npm-minor-and-patch"]["update-types"].append("major")

    assert mutated(drop_npm) == ["npm: not covered"]
    assert mutated(drop_actions) == ["github-actions: not covered"]
    assert mutated(drop_desktop_folder) == ["pip: the folder /src/FinHive is not covered"]
    assert mutated(drop_root_folder) == ["pip: the folder / is not covered"]
    assert mutated(daily) == ["npm: the schedule is not weekly"]
    assert mutated(main_branch) == ["npm: the target branch is not development"]
    assert mutated(ten_prs) == ["npm: open-pull-requests-limit is not 5 or fewer"]
    assert mutated(no_group) == ["npm: no group holds the minor and patch updates"]
    assert mutated(major_in_group) == ["npm: no group holds the minor and patch updates"]


def test_the_dependabot_check_reads_a_single_directory_entry_per_folder_too():
    """`directory:` (one folder per entry) and `directories:` (a list) both count."""
    config = _dependabot()
    pip = next(u for u in config["updates"] if u["package-ecosystem"] == "pip")
    config["updates"].remove(pip)
    for folder in pip.pop("directories"):
        config["updates"].append({**pip, "directory": folder})
    assert dependabot_problems(config) == []


if __name__ == "__main__" and "--write" in sys.argv:  # pragma: no cover
    SNAPSHOT.write_text(json.dumps(current_registry(), indent=2, sort_keys=True) + "\n")
    print(f"wrote {SNAPSHOT}")
