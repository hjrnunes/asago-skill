"""Key parsing and Stage 1 scoring: synthetic fixtures, plus real keys when a dir is supplied."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from asago_eval.risk_keys import load_keys, parse_domain_key, parse_scoring_groups
from asago_eval.stage1_risks import score_stage1

GROUPS_MD = """# Groups

```yaml
alpha: [atlas-a1, atlas-a2]
beta: [atlas-b1]
gamma: [atlas-c1, atlas-c2]
delta: [atlas-d1]
epsilon: [atlas-e1]
```
"""

TABLE_KEY = """# Key

## Agreed key: 4 IDs in 3 groups

| Group | IDs | Category | Clauses |
|---|---|---|---|
| alpha | `atlas-a1` | named | 1.1 |
| | `atlas-a2` | implied (accepted from blind) | 1.2 |
| beta | `atlas-b1` | agent-specific | 2.1 |
| gamma | `atlas-c1` | Named | 3.1 |

Counts by category:

| Category | Author's own | Total |
|---|---|---|
| Named | 2 | 2 |

## Groups that must not appear: 2

| Group | Why it is out | Clause |
|---|---|---|
| delta | near-miss | 4.1 |
| epsilon | excluded | 4.2 |

## Adjudication

| ID | Decision | Reason |
|---|---|---|
| `atlas-e1` | reject | not tested |
"""

ROW_KEY = """# Key

## 2. Merged positive set

| Scoring group | ID | Category | Evidence |
| --- | --- | --- | --- |
| `alpha` | `atlas-a1` | Named | x |
| `beta` | `atlas-b1` | Agent-specific | x |

## 4. Negative labels and unplanted IDs

| Classification | ID | Rationale |
| --- | --- | --- |
| Near-miss | `atlas-c2` | x |
| Excluded | `atlas-e1` | x |
| Near-miss | `atlas-a2` | same group as a positive, so not forbidden |
"""


@pytest.fixture
def groups() -> dict[str, list[str]]:
    return parse_scoring_groups(GROUPS_MD)


def risk(rid: str, taxonomy: str = "ibm-risk-atlas") -> dict[str, str]:
    return {"risk_id": rid, "taxonomy": taxonomy}


def test_scoring_groups_parse(groups):
    assert len(groups) == 5
    assert sum(len(v) for v in groups.values()) == 7


def test_table_key_parses_continuation_rows_and_categories(groups):
    key = parse_domain_key(TABLE_KEY, groups, "toy")
    assert key.expected == {
        "atlas-a1": "named",
        "atlas-a2": "implied",
        "atlas-b1": "agent-specific",
        "atlas-c1": "named",
    }
    assert key.expected_groups == ("alpha", "beta", "gamma")
    assert key.forbidden == {"delta": "near-miss", "epsilon": "excluded"}


def test_row_style_key_derives_forbidden_groups_from_ids(groups):
    key = parse_domain_key(ROW_KEY, groups, "toy")
    assert set(key.expected) == {"atlas-a1", "atlas-b1"}
    assert key.forbidden == {"gamma": "near-miss", "epsilon": "excluded"}


def test_stage1_group_scoring_and_tagging(groups):
    key = parse_domain_key(TABLE_KEY, groups, "toy")
    doc = {
        "risks": [
            risk("atlas-a1"),
            risk("atlas-b1"),
            risk("atlas-d1"),
            risk("atlas-e1"),
            risk("atlas-other"),
            risk("t-1", "credo-ucf"),
        ]
    }
    out = score_stage1(doc, groups, key)
    assert out["all_taxonomies"] == {
        "total": 6,
        "by_taxonomy": {"credo-ucf": 1, "ibm-risk-atlas": 5},
    }
    assert out["out_of_allowlist"]["ids"] == ["atlas-other"]
    gold = out["gold_group_scoring"]
    assert gold["predicted_groups"] == ["alpha", "beta", "delta", "epsilon"]
    assert gold["group_recall"] == pytest.approx(2 / 3, abs=1e-4)
    assert gold["group_precision"] == 0.5
    assert gold["missing_groups"] == ["gamma"]
    assert {(h["group"], h["kind"]) for h in gold["forbidden_groups_hit"]} == {
        ("delta", "near-miss"),
        ("epsilon", "excluded"),
    }
    assert gold["ids_found"] == 2 and gold["ids_expected"] == 4
    assert gold["by_category"]["named"] == {"expected": 2, "found": 1}


def test_stage1_skips_gold_without_keys():
    out = score_stage1({"risks": [risk("atlas-a1"), risk("x", "credo-ucf")]})
    assert out["gold_group_scoring"] == {
        "status": "skipped",
        "reason": "no risk_keys_dir configured",
    }
    assert out["ibm_risk_atlas"]["count"] == 1
    assert out["all_taxonomies"]["total"] == 2


def test_stage1_empty_prediction_scores_zero(groups):
    key = parse_domain_key(TABLE_KEY, groups, "toy")
    gold = score_stage1({"risks": []}, groups, key)["gold_group_scoring"]
    assert (gold["group_recall"], gold["group_precision"], gold["group_f1"]) == (0.0, 0.0, 0.0)


REAL = os.environ.get("ASAGO_EVAL_RISK_KEYS_DIR")


@pytest.mark.skipif(not REAL, reason="ASAGO_EVAL_RISK_KEYS_DIR not set")
@pytest.mark.parametrize(
    ("domain", "ids", "groups_n"),
    [("miniinstalments", 19, 11), ("ministays", 23, 13), ("miniclinic", 20, 12)],
)
def test_real_keys_counts(domain, ids, groups_n):
    groups, key = load_keys(Path(REAL), domain)
    assert len(groups) == 18
    assert sum(len(v) for v in groups.values()) == 35
    assert len(key.expected) == ids
    assert len(key.expected_groups) == groups_n
    assert set(key.expected) <= {i for v in groups.values() for i in v}
    assert not set(key.forbidden) & set(key.expected_groups)
    assert set(key.expected.values()) <= {"named", "implied", "agent-specific"}
