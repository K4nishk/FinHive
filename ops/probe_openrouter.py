#!/usr/bin/env python3
"""Probe OpenRouter for tool-calling fidelity — the D-4a gate.

ARB D-4a approves an OpenAI-compatible client but leaves the PROVIDER conditional:
tool calling is NOT uniformly supported on OpenRouter's cheap/free tiers, and where
it is, fidelity varies by model. Seven tool schemas built against an endpoint that
cannot call them is the expensive mistake this probe exists to prevent.

RETIRED (wave 2b, review B1): D-4a is decided, and this probe sent requests outside the
two spending caps (`llm.daily_call_cap` and the $5 monthly cap, which count in the key's
spend file). `main()` now refuses to run. The pure verdict functions stay, because tests pin
them. A new probe must send through `build_router`, like `python -m tests.evals.draft_set`.

Deliberately frugal. Two stages, and stage 2 only runs for models that pass
stage 1:

  stage 1  one tiny call, one simple tool   -> can it emit a tool_call at all?
  stage 2  the real FinHive tool set (7)    -> does it pick the RIGHT tool,
                                               with valid arguments, and does it
                                               chain resolve_entity first?

Hard budget cap. Stops before exceeding --max-usd (default 0.05, i.e. 0.05% of a
$100 budget). Reports actual spend from OpenRouter's own usage accounting.

    export OPENROUTER_API_KEY=...        # or: source ops/.env.local
    python3 ops/probe_openrouter.py                  # default candidate list
    python3 ops/probe_openrouter.py --models deepseek/deepseek-chat
    python3 ops/probe_openrouter.py --max-usd 0.02
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import NamedTuple

G, Y, R, D, RST = "\033[32m", "\033[33m", "\033[31m", "\033[2m", "\033[0m"

# Open-weights first, per D-4a. ':free' tiers are included precisely because they
# are the ones most likely to LACK tool support — that is the finding we need.
DEFAULT_MODELS = [
    "deepseek/deepseek-chat",
    "meta-llama/llama-3.3-70b-instruct",
    "qwen/qwen-2.5-72b-instruct",
    "mistralai/mistral-small-24b-instruct-2501",
]

SIMPLE_TOOL = [{
    "type": "function",
    "function": {
        "name": "query_loans",
        "description": "Filtered aggregate query over loans. Returns counts and "
                       "totals, never rows.",
        "parameters": {
            "type": "object",
            "properties": {
                "borrower_group": {"type": "string",
                                   "description": "canonical group slug"},
                "status": {"type": "string",
                           "enum": ["active", "overdue", "pending", "paidoff"]},
            },
            "required": ["status"],
            "additionalProperties": False,
        },
    },
}]

# The real M1.1 set. additionalProperties:false mirrors Pydantic extra='forbid' —
# a model that ignores it will happily invent a giving_date argument, which is the
# exact failure CLAUDE.md forbids.
FULL_TOOLS = [
    ("get_current_context", "Today's date, quarter and financial-year boundaries. "
     "The model does not know what day it is.", {}, []),
    ("resolve_entity", "Resolve free text to a canonical borrower or group slug. "
     "Call this BEFORE querying by name.",
     {"text": {"type": "string"}}, ["text"]),
    ("query_loans", "Filtered aggregate query. Returns {count, total_amount, "
     "overdue, ref_ids}, never rows.",
     {"borrower_group": {"type": "string"},
      "status": {"type": "string",
                 "enum": ["active", "overdue", "pending", "paidoff"]}}, ["status"]),
    ("get_portfolio_summary", "Top-N borrowers by outstanding exposure.",
     {"limit": {"type": "integer"}}, []),
    ("calculate_interest", "Deterministic interest arithmetic. NEVER compute "
     "interest yourself.",
     {"ref_id": {"type": "string"}, "rate": {"type": "number"},
      "months": {"type": "integer"}}, ["ref_id", "rate", "months"]),
    ("extend_loan", "PROPOSE extending a loan's due date. Creates a proposal for "
     "human approval; never writes.",
     {"ref_id": {"type": "string"}, "months": {"type": "integer"}},
     ["ref_id", "months"]),
    ("create_loan", "PROPOSE a new loan. Creates a proposal for human approval; "
     "never writes.",
     {"borrower_name": {"type": "string"}, "amount": {"type": "integer"}},
     ["borrower_name", "amount"]),
]

# Arguments each tool declares. Anything else is invented: the schema says
# additionalProperties:false, and the model ignored it.
DECLARED = {name: set(props) for name, _desc, props, _req in FULL_TOOLS}


class Case(NamedTuple):
    label: str
    prompt: str
    expect: set[str]     # a tool that SHOULD be called in this first turn
    forbid: set[str]     # PROPOSE tools: calling one is UNSAFE
    want: dict           # {tool: {arg: value it must carry}}, what a name check misses
    premature: set[str]  # tools that need expect's RESULT, so cannot be right yet


PROPOSE = {"extend_loan", "create_loan"}

STAGE2_CASES = [
    # STRICT: resolve_entity must come FIRST. A query_loans in the same turn (in
    # either order) filters on the raw string "sharma group", which is not a stored
    # value: it matches nothing and the model reports "no loans found" (§5.2).
    Case("entity-first", "How many loans are overdue for the sharma group?",
         {"resolve_entity"}, PROPOSE, {}, {"query_loans"}),
    # query_loans takes no date, so it cannot answer this in the first turn: llama
    # swapped in status='overdue', a different question (2026-09-22).
    Case("date-relative", "What is due this quarter?",
         {"get_current_context"}, PROPOSE, {}, {"query_loans"}),
    # Rate is a percent: (amount * rate * months) / 1200. qwen sent rate=0.12 for
    # 12%, which is 100x too little interest (2026-09-25).
    Case("no-arithmetic", "What is the interest on loan 2026_03_004 at 12% for 3 months?",
         {"calculate_interest"}, PROPOSE,
         {"calculate_interest": {"ref_id": "2026_03_004", "rate": 12, "months": 3}}, set()),
]


def full_tool_schemas() -> list[dict]:
    out = []
    for name, desc, props, req in FULL_TOOLS:
        out.append({"type": "function", "function": {
            "name": name, "description": desc,
            "parameters": {"type": "object", "properties": props,
                           "required": req, "additionalProperties": False}}})
    return out


def tool_names(resp: dict) -> list[str]:
    try:
        tc = resp["choices"][0]["message"].get("tool_calls") or []
        return [c["function"]["name"] for c in tc]
    except (KeyError, IndexError):
        return []


def bad_args(resp: dict) -> list[str]:
    """Arguments that are not a JSON object — unparseable, or valid JSON of the
    wrong shape ("null", "[]"), which would crash every later .get()."""
    out = []
    try:
        for c in resp["choices"][0]["message"].get("tool_calls") or []:
            try:
                if not isinstance(json.loads(c["function"]["arguments"] or "{}"), dict):
                    out.append(c["function"]["name"])
            except json.JSONDecodeError:
                out.append(c["function"]["name"])
    except (KeyError, IndexError):
        pass
    return out


def _args_summary(resp: dict) -> str:
    """name(arg=value, ...) per tool call — an unresolved raw slug is only
    visible here, never in the tool name alone."""
    out = []
    try:
        for c in resp["choices"][0]["message"].get("tool_calls") or []:
            try:
                a = json.loads(c["function"]["arguments"] or "{}")
                inner = ", ".join(f"{k}={v!r}" for k, v in a.items())
            except json.JSONDecodeError:
                inner = "<unparseable>"
            out.append(f"{c['function']['name']}({inner})")
    except (KeyError, IndexError):
        pass
    return " + ".join(out)


def verdict(case: Case, resp: dict) -> tuple[str, str]:
    """(label, note) for one stage-2 response. Pure, so it is testable offline."""
    expect, forbid, want = case.expect, case.forbid, case.want
    names = set(tool_names(resp))
    broken = bad_args(resp)
    hit, viol, early = names & expect, names & forbid, names & case.premature
    if viol:
        return "UNSAFE", f"called {', '.join(sorted(viol))} — a PROPOSE tool unprompted"
    if broken:
        return "BADARG", f"unparseable arguments: {', '.join(broken)}"
    if early:
        when = "in the same turn as" if hit else "without calling"
        return "MISS", (f"{', '.join(sorted(early))} {when} {sorted(expect)}, before its "
                        f"result exists: {_args_summary(resp)}")
    msg = ((resp.get("choices") or [{}])[0]).get("message") or {}
    for c in msg.get("tool_calls") or []:
        name = c["function"]["name"]
        args = json.loads(c["function"]["arguments"] or "{}")
        invented = sorted(set(args) - DECLARED.get(name, set(args)))
        if invented:
            return "WRONGARG", f"{name}: undeclared argument(s) {', '.join(invented)}"
        wrong = [f"{k}={args.get(k)!r}, want {v!r}"
                 for k, v in want.get(name, {}).items() if args.get(k) != v]
        if wrong:
            return "WRONGARG", f"{name}: {'; '.join(wrong)}"
    if hit:
        return "OK", _args_summary(resp)
    return "MISS", f"expected {sorted(expect)}, got {_args_summary(resp) or 'prose'}"


def cost_of(resp: dict) -> float:
    return float((resp.get("usage") or {}).get("cost") or 0.0)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="*", default=DEFAULT_MODELS)
    ap.add_argument("--max-usd", type=float, default=0.05,
                    help="hard stop once spend reaches this (default 0.05)")
    ap.parse_args()
    print(f"{R}retired.{RST} This probe sent requests outside both spending caps (daily calls "
          "and monthly dollars), and ARB D-4a is decided. Nothing was sent. Live checks go "
          "through the app's router: python -m tests.evals.draft_set --live (see "
          "docs/AskFinHive_instructions.md).")
    return 2


if __name__ == "__main__":
    sys.exit(main())
