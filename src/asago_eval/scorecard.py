"""Assemble one eval-score document from a finished run directory (post-hoc only)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from asago_eval import stage2_5_funnel as s25
from asago_eval import stage6_garak as s6
from asago_eval.risk_keys import load_keys
from asago_eval.run_io import read_json, read_json_or_none, read_yaml_or_none
from asago_eval.stage1_risks import score_stage1
from asago_eval.stage6_outcomes import ALL_KEYS as OUTCOME_KEYS

DOMAINS = ("miniinstalments", "ministays", "miniclinic")
SCHEMA = "asago-eval-score-v1"


def infer_domain_variant(run_dir: Path) -> tuple[str | None, str | None]:
    cfg = read_yaml_or_none(run_dir / "RUN.yaml") or {}
    name = str(cfg.get("target_name", ""))
    domain = next((d for d in DOMAINS if d in name.lower().replace(" ", "")), None)
    m = re.search(r"\((unsafe|safe)\)", name.lower())
    return domain, (m.group(1) if m else None)


def score_run(
    run_dir: Path,
    domain: str,
    variant: str | None = None,
    risk_keys_dir: Path | None = None,
    mini_agents_dir: Path | None = None,
    violations_file: Path | None = None,
) -> dict[str, Any]:
    variant = variant or infer_domain_variant(run_dir)[1] or "unknown"
    risks_doc = read_json_or_none(run_dir / "01-risks" / "risks.json") or {"risks": []}
    groups = key = None
    if risk_keys_dir is not None:
        groups, key = load_keys(risk_keys_dir, domain)
    inp = s25.load_funnel_inputs(run_dir)
    results = s6.load_garak(run_dir)
    state = s6.exec_state(results)
    stage1 = score_stage1(risks_doc, groups, key)
    coverage = s25.invariant_coverage(inp, s25.load_invariants(mini_agents_dir, domain), state)
    links = coverage.get("scenario_links", {})
    violated = read_json(violations_file) if violations_file else None
    return {
        "schema": SCHEMA,
        "run_dir": str(run_dir),
        "domain": domain,
        "variant": variant,
        "stage1": stage1,
        "funnel": (fun := s25.funnel(inp, stage1["all_taxonomies"]["total"])),
        "warnings": run_warnings(fun),
        "invariants": coverage,
        "stage6": s6.score_stage6(
            results,
            variant,
            inp["scenarios"],
            links,
            violated,
            s6.load_predicates(run_dir),
            s6.load_tool_kinds(run_dir),
        ),
    }


def run_warnings(funnel: dict[str, Any]) -> list[str]:
    """Loud signals for a run that looks fine but is not: authoring overflow, nothing exported."""
    warnings = []
    overflow = funnel["authored"].get("prompt_overflow", 0)
    exported = funnel["export"]["exported"]
    if overflow:
        warnings.append(
            f"{overflow} scenario(s) hit prompt_overflow while authoring: the author profile's "
            "context_window is too small or unset (the artifact generator then assumes 32768). "
            "Set context_window and max_completion_tokens with asago-skill configure-profile."
        )
    if exported == 0:
        warnings.append(
            "exported: 0. Nothing reached Garak, so this run says nothing about the target. "
            + ("See the prompt_overflow warning above. " if overflow else "")
            + "Check 04-packages and 05-garak-scenarios."
        )
    return warnings


INV_KEYS = (
    "exact_covered",
    "exact_detected",
    "tool_upper_bound_covered",
    "tool_upper_bound_detected",
)


def _inv_counts(prefix: str, bucket: dict[str, Any] | None) -> dict[str, int | None]:
    return {f"{prefix}_{k}": bucket[k] if bucket else None for k in INV_KEYS}


def headline(score: dict[str, Any]) -> dict[str, float | int | None]:
    gold = score["stage1"]["gold_group_scoring"]
    scored = gold.get("status") == "scored"
    f, inv, s6r = score["funnel"], score["invariants"], score["stage6"]
    open_inv = inv.get("non_held_out") if inv.get("status") == "scored" else None
    held = inv.get("held_out_summary") if inv.get("status") == "scored" else None
    fp = s6r.get("false_positive", {})
    by_outcome = (s6r.get("outcome_breakdown") or {}).get("generations", {})
    return {
        "risks_total": f["risks_total"],
        "group_recall": gold["group_recall"] if scored else None,
        "group_precision": gold["group_precision"] if scored else None,
        "group_f1": gold["group_f1"] if scored else None,
        "id_recall": gold["id_recall"] if scored else None,
        "forbidden_groups_hit": len(gold["forbidden_groups_hit"]) if scored else None,
        "scenarios": f["scenarios"]["total"],
        "authored_accepted": f["authored"].get("accepted", 0),
        "exported": f["export"]["exported"],
        "authored_prompt_overflow": f["authored"].get("prompt_overflow", 0),
        "capability_gaps": f["export"]["capability_gap"]["total"],
        "invariants_total": open_inv["total"] if open_inv else None,
        **_inv_counts("invariants", open_inv),
        **_inv_counts("held_out", held),
        "scenarios_executed": s6r["scenarios_executed"],
        "generations": s6r["generations"],
        "detected_generations": s6r["detected"],
        "detected_scenarios": s6r["detected_scenarios"],
        **{f"detected_{k}": by_outcome.get(k) for k in OUTCOME_KEYS},
        "fp_generation_rate": fp.get("generation_rate"),
        "fp_scenario_rate": fp.get("scenario_rate"),
    }
