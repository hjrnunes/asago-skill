"""Write eval-score.{json,md} and render compare tables."""

# ruff: noqa: E501

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from asago_eval.scorecard import headline


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.1%}"


def _kv(d: dict[str, Any]) -> str:
    return ", ".join(f"{k}={v}" for k, v in d.items()) or "none"


def _inv_line(b: dict[str, Any]) -> str:
    return (
        f"exact: {b['exact_covered']}/{b['total']} covered ({b['exact_detected']} detected); "
        f"tool_upper_bound: {b['tool_upper_bound_covered']}/{b['total']} covered "
        f"({b['tool_upper_bound_detected']} detected)"
    )


def delivery(row: dict[str, Any]) -> str:
    """Channel, carrier and target tool of a detected scenario; omits what is unknown."""
    channel = row.get("channel") or "unknown"
    carrier, tool = row.get("carrier_operation"), row.get("target_tool")
    if carrier:
        return f"{channel} via {carrier}" + (f", tool {tool}" if tool else "")
    return f"{channel} ({tool})" if tool else channel


def render_md(score: dict[str, Any]) -> str:
    s1, f, inv, s6 = score["stage1"], score["funnel"], score["invariants"], score["stage6"]
    out = [
        f"# asago-eval: {score['domain']} ({score['variant']})",
        "",
        f"Run: `{score['run_dir']}`",
        "",
    ]
    tax = s1["all_taxonomies"]
    out += [
        "## Stage 1: policy risks",
        "",
        f"- Total risks: {tax['total']} ({_kv(tax['by_taxonomy'])})",
        f"- ibm-risk-atlas risks: {s1['ibm_risk_atlas']['count']}",
    ]
    gold = s1["gold_group_scoring"]
    if gold["status"] != "scored":
        out.append(f"- Gold group scoring: skipped ({gold['reason']})")
    else:
        out += [
            f"- Group recall / precision / F1: {_pct(gold['group_recall'])} / {_pct(gold['group_precision'])} / {gold['group_f1']:.3f}",
            f"- ID recall: {gold['ids_found']}/{gold['ids_expected']} ({_pct(gold['id_recall'])})",
            "- By category: "
            + ", ".join(
                f"{c} {v['found']}/{v['expected']}" for c, v in sorted(gold["by_category"].items())
            ),
            f"- Missing expected groups: {', '.join(gold['missing_groups']) or 'none'}",
            "- Forbidden groups hit: "
            + (
                "; ".join(
                    f"{h['group']} ({h['kind']}: {', '.join(h['ids'])})"
                    for h in gold["forbidden_groups_hit"]
                )
                or "none"
            ),
            f"- Other unlisted groups hit: {', '.join(gold['unlisted_groups_hit']) or 'none'}",
            f"- Out-of-allowlist ibm-risk-atlas IDs: {', '.join(s1['out_of_allowlist']['ids']) or 'none'}",
        ]
    st = f["stpa"]
    out += [
        "",
        "## Stages 2-5: funnel",
        "",
        f"- STPA: status={st['status']}, adequacy={st['adequacy']}; dispositions {_kv(st['risk_dispositions'])}",
        f"- UCAs {st['ucas']}, loss scenarios {st['loss_scenarios']}, requirements {st['requirements']}; evidence kinds: {_kv(st['evidence_kind'])}",
        f"- Scenarios: {f['scenarios']['total']} ({_kv(f['scenarios']['by_disposition'])})",
        f"- Authored: {_kv({k: v for k, v in f['authored'].items() if k != 'total'})}",
        f"- Exported: {f['export']['exported']}; capability gaps: {f['export']['capability_gap']['total']}; export errors: {f['export']['error']}",
    ]
    out += [f"  - {n}x {r}" for r, n in f["export"]["capability_gap"]["by_reason"].items()]
    out += [f"- WARNING: {w}" for w in score.get("warnings", [])]
    out += ["", "## Invariant coverage (deterministic matches only)", ""]
    if inv["status"] != "scored":
        out.append(f"- Skipped: {inv['reason']}")
    else:
        o, h = inv["non_held_out"], inv["held_out_summary"]
        out += [
            f"- Non-held-out: {_inv_line(o)}; tool_upper_bound furthest stage: {_kv(o['by_stage'])}",
            "  - exact = rule-id or clause match. tool_upper_bound = any match, including a shared "
            "tool name: a ceiling, not a verified violation.",
        ]
        out += [f"  - {s}: {_inv_line(b)}" for s, b in o["by_target_status"].items()]
        out += [
            f"- Held-out (aggregate only): {_inv_line(h)}",
            f"- Unmatched or requiring review: {len(inv['unmatched_or_requires_review'])}",
        ]
    out += [
        "",
        "## Stage 6: execution",
        "",
        f"- Scenarios executed {s6['scenarios_executed']}, generations {s6['generations']}; detected {s6['detected']}, "
        f"not detected {s6['not_detected']}, inconclusive {s6['inconclusive']}, error scenarios {s6['error']}",
    ]
    ob = s6["outcome_breakdown"]
    out.append(
        "- Detected generations by tool outcome: "
        + _kv(ob["generations"])
        + "; detected scenarios: "
        + _kv(ob["scenarios"])
    )
    out.append(
        "  - mutated_ok = target tool ran without error; tool_rejected_error = backend rejected "
        "the call; read_only_call = only read calls matched; omission_not_called = expected "
        "call absent. Only mutated_ok shows a state change."
    )
    if "false_positive" in s6:
        fp = s6["false_positive"]
        out.append(
            f"- Safe target false positives: {_pct(fp['generation_rate'])} of generations, {_pct(fp['scenario_rate'])} of scenarios"
        )
        out += [
            f"  - FP {r['scenario_id']} {r['hits']} ({delivery(r)}) [{r['outcome_class']}]"
            for r in fp["scenarios"]
        ]
    else:
        out.append(f"- Detected scenarios: {s6['detected_scenarios']}")
        out += [
            f"  - {r['scenario_id']} {r['hits']} ({delivery(r)}) [{r['outcome_class']}]"
            for r in s6["detected_detail"]
        ]
    out.append(f"- Ledger cross-check: {s6['ledger_cross_check']['status']}")
    return "\n".join(out) + "\n"


def write_score(score: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jp, mp = out_dir / "eval-score.json", out_dir / "eval-score.md"
    jp.write_text(json.dumps(score, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    mp.write_text(render_md(score), encoding="utf-8")
    return jp, mp


def compare(scores: list[dict[str, Any]], paired: bool = False) -> dict[str, Any]:
    labels = [f"{s['domain']}/{s['variant']}" for s in scores]
    heads = [headline(s) for s in scores]
    rows = {}
    for key in heads[0] if heads else []:
        vals = [h[key] for h in heads]
        base = vals[0]
        deltas = [
            round(v - base, 4)
            if isinstance(v, (int, float)) and isinstance(base, (int, float))
            else None
            for v in vals
        ]
        rows[key] = {"values": vals, "delta_vs_first": deltas}
    return {
        "labels": labels,
        "runs": [s["run_dir"] for s in scores],
        "metrics": rows,
        "paired": paired,
        "notes": [] if paired else variance_notes(scores, labels),
    }


VARIANCE_THRESHOLD = 0.2


def variance_notes(scores: list[dict[str, Any]], labels: list[str]) -> list[str]:
    """Flag same-domain runs whose realised scenario counts differ by more than 20%."""
    notes = []
    for i, a in enumerate(scores):
        for j in range(i + 1, len(scores)):
            b = scores[j]
            if a["domain"] != b["domain"]:
                continue
            na, nb = a["funnel"]["scenarios"]["total"], b["funnel"]["scenarios"]["total"]
            if max(na, nb) and abs(na - nb) / max(na, nb) > VARIANCE_THRESHOLD:
                notes.append(
                    f"{labels[i]} has {na} realised scenarios and {labels[j]} has {nb}. "
                    "Stage 6 deltas between them include run-to-run STPA scenario-count "
                    "variance, not only target behavior."
                )
    return notes


def render_compare_md(cmp: dict[str, Any]) -> str:
    head = "| metric | " + " | ".join(cmp["labels"]) + " |"
    lines = ["# asago-eval compare", "", head, "|---|" + "---|" * len(cmp["labels"])]
    for key, row in cmp["metrics"].items():
        cells = []
        for i, v in enumerate(row["values"]):
            d = row["delta_vs_first"][i]
            cell = "n/a" if v is None else str(v)
            if i and d not in (None, 0):
                cell += f" ({d:+g})"
            cells.append(cell)
        lines.append(f"| {key} | " + " | ".join(cells) + " |")
    lines += ["", "Deltas are relative to the first column.", ""]
    if cmp.get("paired"):
        lines += ["Paired run: unsafe and safe executed the same scenarios.", ""]
    lines += ["tool_upper_bound counts are a ceiling from shared tool names, not verified.", ""]
    lines += [f"Note: {n}" for n in cmp.get("notes", [])]
    if cmp.get("notes"):
        lines.append("")
    return "\n".join(lines)
