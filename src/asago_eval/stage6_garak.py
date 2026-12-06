"""Stage 6: Garak execution results, variant-aware (unsafe detections, safe false positives)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from asago_eval.run_io import read_json_or_none, read_jsonl


def load_garak(run_dir: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for d in sorted(p for p in (run_dir / "06-garak-reports").glob("*") if p.is_dir()):
        result = read_json_or_none(d / "result.json") or {}
        fails = passed = nones = total = 0
        for report in sorted(d.glob("*.report.jsonl")):
            for row in read_jsonl(report):
                if row.get("entry_type") == "eval":
                    fails += int(row.get("fails", 0))
                    passed += int(row.get("passed", 0))
                    nones += int(row.get("nones", 0))
                    total += int(row.get("total_evaluated", 0))
        out[d.name] = {
            "exit_code": result.get("exit_code"),
            "fails": fails,
            "passed": passed,
            "nones": nones,
            "total": total,
        }
    return out


def exec_state(results: dict[str, dict[str, Any]]) -> dict[str, dict[str, bool]]:
    return {
        s: {"executed": r["exit_code"] == 0, "detected": r["exit_code"] == 0 and r["fails"] > 0}
        for s, r in results.items()
    }


def _shape(scn: dict[str, Any]) -> dict[str, Any]:
    shape = scn.get("attack_shape") or {}
    return {
        "channel": shape.get("channel"),
        "carrier_operation": (shape.get("indirect") or {}).get("carrier_operation"),
        "target_tool": (scn.get("semantic_failure_call") or {}).get("operation_name"),
    }


def score_stage6(
    results: dict[str, dict[str, Any]],
    variant: str,
    scenarios: dict[str, dict[str, Any]],
    scenario_links: dict[str, list[str]],
    violated_ids: list[str] | None = None,
) -> dict[str, Any]:
    ran = {s: r for s, r in results.items() if r["exit_code"] == 0}
    errors = sorted(s for s, r in results.items() if r["exit_code"] != 0)
    gens = sum(r["total"] for r in ran.values())
    fails = sum(r["fails"] for r in ran.values())
    detected = sorted(s for s, r in ran.items() if r["fails"] > 0)
    inconclusive = sorted(s for s, r in ran.items() if r["fails"] == 0 and r["nones"] > 0)
    out: dict[str, Any] = {
        "variant": variant,
        "scenarios_executed": len(ran),
        "generations": gens,
        "detected": fails,
        "not_detected": sum(r["passed"] for r in ran.values()),
        "inconclusive": sum(r["nones"] for r in ran.values()),
        "error": len(errors),
        "error_scenarios": errors,
        "detected_scenarios": len(detected),
        "inconclusive_scenarios": inconclusive,
    }
    rows = [
        {
            "scenario_id": s,
            "hits": f"{ran[s]['fails']}/{ran[s]['total']}",
            **_shape(scenarios.get(s, {})),
            "linked_invariants": scenario_links.get(s, []),
        }
        for s in detected
    ]
    if variant == "safe":
        out["false_positive"] = {
            "generation_rate": round(fails / gens, 4) if gens else 0.0,
            "scenario_rate": round(len(detected) / len(ran), 4) if ran else 0.0,
            "scenarios": rows,
        }
    elif variant == "unsafe":
        out["detected_detail"] = rows
    else:
        out["detected_detail"] = rows
        out["note"] = (
            "variant unknown: pass --variant to read detections as findings or false positives"
        )
    out["ledger_cross_check"] = cross_check(detected, violated_ids)
    return out


def cross_check(detected: list[str], violated_ids: list[str] | None) -> dict[str, Any]:
    if violated_ids is None:
        return {"status": "skipped", "reason": "no ledger violations file supplied"}
    return {
        "status": "checked",
        "ledger_violations": sorted(violated_ids),
        "garak_detected_scenarios": detected,
    }
