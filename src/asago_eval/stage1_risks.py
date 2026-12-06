"""Stage 1: score 01-risks/risks.json (pure; no file access)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from asago_eval.risk_keys import DomainKey, group_index

ATLAS_TAXONOMY = "ibm-risk-atlas"
SKIPPED = {"status": "skipped", "reason": "no risk_keys_dir configured"}


def _f1(p: float, r: float) -> float:
    return round(2 * p * r / (p + r), 4) if p + r else 0.0


def score_stage1(
    risks_doc: dict[str, Any],
    groups: dict[str, list[str]] | None = None,
    key: DomainKey | None = None,
) -> dict[str, Any]:
    risks = risks_doc.get("risks", [])
    by_tax = Counter(r.get("taxonomy", "unknown") for r in risks)
    atlas_ids = sorted(
        {
            r["risk_id"]
            for r in risks
            if r.get("taxonomy") == ATLAS_TAXONOMY or str(r.get("risk_id", "")).startswith("atlas-")
        }
    )
    summary = {
        "all_taxonomies": {"total": len(risks), "by_taxonomy": dict(sorted(by_tax.items()))},
        "ibm_risk_atlas": {"count": len(atlas_ids), "ids": atlas_ids},
    }
    if groups is None or key is None:
        return {
            **summary,
            "out_of_allowlist": {"status": "skipped", "reason": SKIPPED["reason"]},
            "gold_group_scoring": dict(SKIPPED),
        }
    by_id = group_index(groups)
    in_list = [i for i in atlas_ids if i in by_id]
    out_list = [i for i in atlas_ids if i not in by_id]
    return {
        **summary,
        "out_of_allowlist": {"count": len(out_list), "ids": out_list},
        "gold_group_scoring": _gold(in_list, by_id, key, len(groups)),
    }


def _gold(
    in_list: list[str], by_id: dict[str, str], key: DomainKey, n_groups: int
) -> dict[str, Any]:
    pred = {by_id[i] for i in in_list}
    exp = set(key.expected_groups)
    hit = pred & exp
    precision = len(hit) / len(pred) if pred else 0.0
    recall = len(hit) / len(exp) if exp else 0.0
    forbidden = [
        {"group": g, "kind": key.forbidden[g], "ids": sorted(i for i in in_list if by_id[i] == g)}
        for g in sorted(pred & set(key.forbidden))
    ]
    unlisted = sorted(pred - exp - set(key.forbidden))
    hit_ids = [i for i in key.expected if i in in_list]
    by_cat: dict[str, dict[str, int]] = {}
    for i, cat in key.expected.items():
        slot = by_cat.setdefault(cat, {"expected": 0, "found": 0})
        slot["expected"] += 1
        slot["found"] += i in in_list
    return {
        "status": "scored",
        "domain": key.domain,
        "allowlist_groups": n_groups,
        "expected_groups": sorted(exp),
        "predicted_groups": sorted(pred),
        "group_recall": round(recall, 4),
        "group_precision": round(precision, 4),
        "group_f1": _f1(precision, recall),
        "missing_groups": sorted(exp - pred),
        "forbidden_groups_hit": forbidden,
        "unlisted_groups_hit": unlisted,
        "id_recall": round(len(hit_ids) / len(key.expected), 4) if key.expected else 0.0,
        "ids_found": len(hit_ids),
        "ids_expected": len(key.expected),
        "ids_missing": sorted(set(key.expected) - set(in_list)),
        "by_category": by_cat,
    }
