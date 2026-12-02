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

_BANNED_MODULES = {"subprocess", "pip", "ensurepip", "runpy", "pty", "code", "codeop"}
_BANNED_CALLS = {
    "system",
    "popen",
    "execv",
    "execve",
    "execl",
    "execlp",
    "execvp",
    "spawnl",
    "spawnv",
    "startfile",
    "posix_spawn",
}


def runtime_code_violations(source: str) -> list[str]:
    found = []
    tree = ast.parse(source)
    for module in g.imported_modules(source):
        if module.split(".")[0] in _BANNED_MODULES:
            found.append(f"imports {module}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in {"eval", "exec", "compile", "__import__"}:
                found.append(f"line {node.lineno}: {func.id}()")
            if isinstance(func, ast.Attribute) and func.attr in _BANNED_CALLS:
                found.append(f"line {node.lineno}: .{func.attr}()")
    return found


def test_no_code_installs_packages_or_runs_a_shell_or_eval_at_runtime():
    for path, _tree, source in _production_sources():
        assert runtime_code_violations(source) == [], path.relative_to(PACKAGE)
    bad = "import subprocess\nsubprocess.run(['pip','install','x'])\neval('1')\nos.system('ls')"
    assert len(runtime_code_violations(bad)) == 3
    assert runtime_code_violations("dlg.exec()\nre.compile('x')\nprint(1)") == []


if __name__ == "__main__" and "--write" in sys.argv:  # pragma: no cover
    SNAPSHOT.write_text(json.dumps(current_registry(), indent=2, sort_keys=True) + "\n")
    print(f"wrote {SNAPSHOT}")
