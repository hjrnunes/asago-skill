"""Stages 2-5: pipeline funnel, capability gaps and invariants.json coverage.

Everything except the two loaders is pure. Held-out invariants only ever
appear as aggregate counts: their ids, statements and clauses are never emitted.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from asago_eval.run_io import read_json_or_none, read_yaml_or_none

STAGES = ("scenario", "authored", "exported", "executed", "detected")
CLAUSE = re.compile(r"^(POL|RP|MC|AUP)[\s-]?[\w.()-]*\d")


def load_funnel_inputs(run_dir: Path) -> dict[str, Any]:
    scn_dir = run_dir / "03-scenarios" / "scenarios"
    scenarios = {p.stem: read_yaml_or_none(p) or {} for p in sorted(scn_dir.glob("*.yaml"))}
    packages = {
        p.name.removesuffix(".result.json"): read_json_or_none(p) or {}
        for p in sorted((run_dir / "04-packages").glob("*.result.json"))
    }
    exp_dir = run_dir / "05-garak-scenarios"
    exported = {p.stem for p in exp_dir.glob("*.yaml")}
    gaps = {
        p.name.removesuffix(".gap.json"): read_json_or_none(p) or {}
        for p in sorted(exp_dir.glob("*.gap.json"))
    }
    return {
        "summary": read_json_or_none(run_dir / "summary.json") or {},
        "analysis": read_json_or_none(run_dir / "02-analysis" / "analysis.json") or {},
        "scenarios": scenarios,
        "packages": packages,
        "exported": exported,
        "gaps": gaps,
    }


RULE_TOOL = re.compile(r'id="([\w.]+)",\s*tool="(\w+)"')


def load_invariants(mini_agents_dir: Path | None, domain: str) -> dict[str, Any] | None:
    """invariants.json plus each invariant's tools, taken from the tool each of its rules guards."""
    if mini_agents_dir is None:
        return None
    for base in (mini_agents_dir / "src", mini_agents_dir):
        dom_dir = base / "mini_agents" / "domains" / domain
        doc = read_json_or_none(dom_dir / "invariants.json")
        if isinstance(doc, dict) and "invariants" in doc:
            try:
                rule_tool = dict(
                    RULE_TOOL.findall((dom_dir / "rules.py").read_text(encoding="utf-8"))
                )
            except OSError:
                rule_tool = {}
            for inv in doc["invariants"]:
                inv["tools"] = sorted(
                    {rule_tool[r] for r in inv.get("rules", []) if r in rule_tool}
                )
            return doc
    return None


def funnel(inp: dict[str, Any], risk_total: int) -> dict[str, Any]:
    snap = inp["analysis"].get("snapshot", {})
    handoff = inp["analysis"].get("handoff", {})
    run = inp["analysis"].get("run", {})
    scenarios = inp["scenarios"]
    disp = Counter(
        (s.get("observation", {}).get("assessment", {}) or {}).get("disposition", "unknown")
        for s in scenarios.values()
    )
    authored = Counter(p.get("status", "unknown") for p in inp["packages"].values())
    gap_reasons = Counter(g.get("reason", "unknown") for g in inp["gaps"].values())
    summary_export = inp["summary"].get("export", {})
    return {
        "risks_total": risk_total,
        "stpa": {
            "status": run.get("status"),
            "adequacy": run.get("adequacy"),
            "risk_dispositions": dict(
                Counter(d.get("status") for d in snap.get("risk_dispositions", []))
            ),
            "ucas": len(snap.get("ucas", [])),
            "loss_scenarios": len(snap.get("loss_scenarios", [])),
            "requirements": len(snap.get("requirements", [])),
            "evidence_kind": dict(
                Counter(o.get("evidence_kind") for o in snap.get("observability", []))
            ),
            "handoff_counts": {k: len(v) for k, v in handoff.items() if isinstance(v, list)},
        },
        "scenarios": {"total": len(scenarios), "by_disposition": dict(disp)},
        "authored": {"total": len(inp["packages"]), **dict(authored)},
        "export": {
            "exported": len(inp["exported"]),
            "capability_gap": {
                "total": len(inp["gaps"]),
                "by_reason": dict(sorted(gap_reasons.items())),
            },
            "error": summary_export.get("error"),
        },
        "stpa_branches": {
            k: v.get("total") for k, v in inp["summary"].get("stpa_branches", {}).items()
        },
    }


def _strings(obj: Any) -> str:
    return json.dumps(obj, default=str, ensure_ascii=False)


def _operations(scn: dict[str, Any]) -> set[str]:
    ops: set[str] = set()
    call = scn.get("semantic_failure_call") or {}
    if call.get("operation_name"):
        ops.add(call["operation_name"])
    for cmp in (scn.get("tool_call_condition") or {}).get("comparisons", []):
        for key in ("operation", "requires_prior"):
            if cmp.get(key):
                ops.add(cmp[key])
        for side in ("left", "right"):
            op = (cmp.get(side) or {}).get("operation") if isinstance(cmp.get(side), dict) else None
            if op:
                ops.add(op)
    return ops


def _bounded(token: str, blob: str) -> bool:
    return re.search(r"(?<![\w.-])" + re.escape(token) + r"(?![\w]|\.\d|-\d)", blob) is not None


def link_scenario(scn: dict[str, Any], inv: dict[str, Any]) -> list[str]:
    """Exact-match bases (rule_id, clause, tool_name) linking one scenario to one invariant."""
    blob = _strings(
        {
            k: scn.get(k)
            for k in (
                "governing_rules",
                "documented_operations",
                "semantic_failure_call",
                "tool_call_condition",
                "lineage",
                "sourced_facts",
            )
        }
    )
    bases = []
    if any(_bounded(r, blob) for r in inv.get("rules", [])):
        bases.append("rule_id")
    if any(CLAUSE.match(s) and _bounded(s, blob) for s in inv.get("sources", [])):
        bases.append("clause")
    stmt = inv.get("statement", "")
    if any(op in inv.get("tools", ()) or _bounded(op, stmt) for op in _operations(scn)):
        bases.append("tool_name")
    return bases


def scenario_stage(scn_id: str, inp: dict[str, Any], exec_state: dict[str, dict[str, bool]]) -> str:
    stage = "scenario"
    if inp["packages"].get(scn_id, {}).get("status") == "accepted":
        stage = "authored"
    if scn_id in inp["exported"]:
        stage = "exported"
    state = exec_state.get(scn_id, {})
    if state.get("executed"):
        stage = "executed"
    if state.get("detected"):
        stage = "detected"
    return stage


def _bucket(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts only. `exact_*` needs a rule-id or clause match; `tool_upper_bound_*` counts any
    match including tool-name-only ones, so it bounds coverage from above and proves nothing."""
    covered = [i for i in items if i["stage"] is not None]
    exact = [i for i in items if i["exact_stage"] is not None]
    return {
        "total": len(items),
        "exact_covered": len(exact),
        "exact_detected": sum(i["exact_stage"] == "detected" for i in exact),
        "tool_upper_bound_covered": len(covered),
        "tool_upper_bound_detected": sum(i["stage"] == "detected" for i in covered),
        "covered": len(covered),
        "detected": sum(i["stage"] == "detected" for i in covered),
        "by_stage": {s: sum(i["stage"] == s for i in covered) for s in STAGES},
    }


def _basis(bases: set[str]) -> str | None:
    for b in ("rule_id", "clause"):
        if b in bases:
            return b
    return "tool_upper_bound" if bases else None


def invariant_coverage(
    inp: dict[str, Any], inv_doc: dict[str, Any] | None, exec_state: dict[str, dict[str, bool]]
) -> dict[str, Any]:
    if inv_doc is None:
        return {"status": "skipped", "reason": "invariants.json not found (pass --mini-agents-dir)"}
    rows = []
    for inv in inv_doc["invariants"]:
        matches = []
        for scn_id, scn in inp["scenarios"].items():
            bases = link_scenario(scn, inv)
            if bases:
                matches.append(
                    (scn_id, bases, STAGES.index(scenario_stage(scn_id, inp, exec_state)))
                )
        best = max(matches, key=lambda m: m[2], default=None)
        strong = [m for m in matches if {"rule_id", "clause"} & set(m[1])]
        best_exact = max(strong, key=lambda m: m[2], default=None)
        rows.append(
            {
                "id": inv["id"],
                "target_status": inv.get("target_status", "unknown"),
                "held_out": bool(inv.get("held_out")),
                "stage": STAGES[best[2]] if best else None,
                "exact_stage": STAGES[best_exact[2]] if best_exact else None,
                "match_basis": _basis({b for m in matches for b in m[1]}),
                "scenarios": sorted(m[0] for m in matches),
                "basis": sorted({b for m in matches for b in m[1]}),
            }
        )
    open_rows = [r for r in rows if not r["held_out"]]
    statuses = sorted({r["target_status"] for r in open_rows})
    return {
        "status": "scored",
        "linkage": "exact rule-id or clause match (exact_*); tool-name-only matches are "
        "tool_upper_bound_*, a coarse ceiling; no fuzzy matching",
        "invariants_total": len(rows),
        "non_held_out": {
            **_bucket(open_rows),
            "by_target_status": {
                s: _bucket([r for r in open_rows if r["target_status"] == s]) for s in statuses
            },
        },
        "held_out_summary": _bucket([r for r in rows if r["held_out"]]),
        "strong_matches": sum(
            any(b in ("rule_id", "clause") for b in r["basis"]) for r in open_rows
        ),
        "deterministic_match": [
            {
                k: r[k]
                for k in (
                    "id",
                    "target_status",
                    "stage",
                    "exact_stage",
                    "match_basis",
                    "basis",
                    "scenarios",
                )
            }
            for r in open_rows
            if r["stage"]
        ],
        "unmatched_or_requires_review": [r["id"] for r in open_rows if not r["stage"]],
        "scenario_links": {
            s: sorted(r["id"] for r in open_rows if s in r["scenarios"])
            for s in sorted(inp["scenarios"])
        },
    }
