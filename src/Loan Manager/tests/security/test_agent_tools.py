"""Ask FinHive's tool surface (OWASP LLM03, ASI03, ASI05, ASI06; lane K).

The agent can only call what `TOOL_SPECS` lists. These tests read that registry,
so a tool added tomorrow is checked the day it lands.
"""

import ast
import re
from pathlib import Path

import pytest
from loan_manager.application.agent.tool_registry import (
    TOOL_SPECS,
    ToolMode,
    ToolRegistry,
    UnknownToolError,
    tool_schemas,
)

AGENT_DIR = Path(__file__).resolve().parents[2] / "loan_manager" / "application" / "agent"

CODE_WORDS = re.compile(
    r"(exec|eval|shell|bash|cmd|command|subprocess|script|python|sql|install|pip|compile|"
    r"import_module|system|popen|spawn|lambda|code)",
    re.I,
)
APPROVAL_WORDS = re.compile(
    r"(approve|approval|reject|revert|undo|rollback|apply|commit|confirm|delete|remove|drop|"
    r"write|save|persist|grant|set_role|promote)",
    re.I,
)
IDENTITY_ARGS = re.compile(
    r"^(user|user_id|userid|role|roles|org|org_id|organisation|organization|tenant|principal|email|"
    r"token|password|api_key|key|session|account|permission|permissions|is_admin)$",
    re.I,
)
MEMORY_WORDS = re.compile(
    r"(memory|remember|note|store|file|path|persist|history|cache|write)", re.I
)
FILE_ARGS = re.compile(
    r"(path|file|filename|dir|directory|url|uri|module|expression|query_string)", re.I
)


def _argument_names(spec) -> list[str]:
    return list(spec.args_model.model_fields)


def test_no_registered_tool_executes_code_a_shell_a_query_or_an_install():
    assert TOOL_SPECS, "the registry is empty"
    for name, spec in TOOL_SPECS.items():
        assert not CODE_WORDS.search(name), f"tool name '{name}' suggests code execution"
        for arg in _argument_names(spec):
            assert not CODE_WORDS.search(arg), f"{name}.{arg} suggests code or a query language"
            assert not FILE_ARGS.search(arg), f"{name}.{arg} takes a path, a url or an expression"
    for schema in tool_schemas():
        fn = schema["function"]
        text = fn["description"].lower()
        assert not re.search(
            r"\b(run (a )?(shell|command|code|script)|execute (code|a command)|"
            r"eval(uate)? (python|code)|sql query|install)\b",
            text,
        ), fn["name"]


def test_the_name_filter_would_catch_an_exec_tool():
    for bad in ("run_shell", "exec_python", "evaluate_expression", "sql_runner", "pip_install"):
        assert CODE_WORDS.search(bad)
    assert not any(
        CODE_WORDS.search(n) for n in ("query_securities", "resolve_entity", "format_inr")
    )


def test_no_tool_can_approve_reject_revert_or_write_outside_the_proposal_queue():
    propose = {n for n, s in TOOL_SPECS.items() if s.mode is ToolMode.PROPOSE}
    assert propose == {
        "extend_security",
        "create_security",
        "update_security",
        "extend_overdue_batch",
    }
    for name in TOOL_SPECS:
        assert not APPROVAL_WORDS.search(name), f"tool '{name}' can finish a change by itself"
    # Only PROPOSE tools draft a change, and READ tools are the others.
    assert {s.mode for s in TOOL_SPECS.values()} == {ToolMode.READ, ToolMode.PROPOSE}


def test_no_tool_argument_carries_an_identity_a_role_or_an_org():
    for name, spec in TOOL_SPECS.items():
        for arg in _argument_names(spec):
            assert not IDENTITY_ARGS.match(arg), f"{name}.{arg} lets the model say who it is"
    assert IDENTITY_ARGS.match("role") and IDENTITY_ARGS.match("user_id")


def test_no_tool_writes_to_a_memory_a_store_or_a_file():
    for name in TOOL_SPECS:
        assert not MEMORY_WORDS.search(name), name
    # No long-term memory in the graph: no checkpointer or store handed to compile(), and no
    # LangGraph saver or store imported, anywhere under the agent package.
    for path in AGENT_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                assert not {k.arg for k in node.keywords} & {"checkpointer", "store"}, (
                    f"{path.name}:{node.lineno} wires a checkpointer or a store"
                )
            if isinstance(node, ast.ImportFrom):
                names = {a.name for a in node.names}
                assert not any(re.search(r"(Saver|Store)$", n) for n in names), path.name
                assert "checkpoint" not in (node.module or ""), path.name


def test_a_registry_refuses_a_handler_for_a_tool_the_code_does_not_declare():
    with pytest.raises(UnknownToolError):
        ToolRegistry({"run_shell": lambda args: {}})
    with pytest.raises(UnknownToolError):
        ToolRegistry({"query_securities": lambda args: {}}).handler("extend_security")
