"""Parse the known-answer risk keys: the scoring groups and one domain key.

The key directory is supplied by path and never copied into this repository.
Expected layout: <dir>/scoring-groups.md and <dir>/merged-keys/<domain>-key.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

ATLAS_ID = re.compile(r"`(atlas-[a-z0-9-]+)`")
CATEGORIES = ("agent-specific", "named", "implied")
KIND_RANK = {"near-miss": 0, "excluded": 1}


@dataclass(frozen=True)
class DomainKey:
    domain: str
    expected: dict[str, str]  # id -> category
    expected_groups: tuple[str, ...]
    forbidden: dict[str, str]  # group -> near-miss | excluded


def parse_scoring_groups(text: str) -> dict[str, list[str]]:
    """Return {group: [ids]} from the machine-readable YAML block."""
    for block in re.findall(r"```yaml\n(.*?)```", text, flags=re.S):
        data = yaml.safe_load(block)
        if isinstance(data, dict) and data and all(isinstance(v, list) for v in data.values()):
            return {str(k): [str(i) for i in v] for k, v in data.items()}
    raise ValueError("no scoring-group YAML block found")


def group_index(groups: dict[str, list[str]]) -> dict[str, str]:
    return {i: g for g, ids in groups.items() for i in ids}


def _sections(text: str) -> list[tuple[str, list[str]]]:
    out: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if line.startswith("## "):
            out.append((line[3:].strip().lower(), []))
        elif out:
            out[-1][1].append(line)
    return out


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _tables(lines: list[str]) -> list[tuple[list[str], list[list[str]]]]:
    tables: list[tuple[list[str], list[list[str]]]] = []
    cur: tuple[list[str], list[list[str]]] | None = None
    for line in lines:
        if not line.strip().startswith("|"):
            cur = None
            continue
        cells = _cells(line)
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if cur is None:
            cur = ([c.lower() for c in cells], [])
            tables.append(cur)
        else:
            cur[1].append(cells)
    return tables


def _col(header: list[str], *names: str) -> int | None:
    for i, h in enumerate(header):
        if h in names:
            return i
    return None


def _category(cell: str) -> str | None:
    low = cell.lower()
    return next((c for c in CATEGORIES if c in low), None)


def _kind(cell: str) -> str:
    return "excluded" if "excluded" in cell.lower() else "near-miss"


def parse_domain_key(text: str, groups: dict[str, list[str]], domain: str) -> DomainKey:
    by_id = group_index(groups)
    expected: dict[str, str] = {}
    forbidden: dict[str, str] = {}
    for title, lines in _sections(text):
        for header, rows in _tables(lines):
            id_col = _col(header, "id", "ids")
            if "agreed key" in title or "merged positive" in title:
                cat_col = _col(header, "category")
                if id_col is None or cat_col is None:
                    continue
                for row in rows:
                    cat = _category(row[cat_col]) if cat_col < len(row) else None
                    if cat is None:
                        continue
                    for i in ATLAS_ID.findall(row[id_col]):
                        expected[i] = cat
            elif "must not appear" in title:
                g_col, why = _col(header, "group"), _col(header, "why it is out")
                if g_col is None or why is None:
                    continue
                for row in rows:
                    _put(forbidden, row[g_col].strip("`"), _kind(row[why]))
            elif "negative labels" in title:
                cls = _col(header, "classification")
                if id_col is None or cls is None:
                    continue
                for row in rows:
                    for i in ATLAS_ID.findall(row[id_col]):
                        if i in by_id:
                            _put(forbidden, by_id[i], _kind(row[cls]))
    exp_groups = tuple(sorted({by_id[i] for i in expected if i in by_id}))
    forbidden = {g: k for g, k in forbidden.items() if g not in exp_groups}
    return DomainKey(domain, expected, exp_groups, forbidden)


def _put(target: dict[str, str], group: str, kind: str) -> None:
    if group not in target or KIND_RANK[kind] > KIND_RANK[target[group]]:
        target[group] = kind


def load_keys(key_dir: Path, domain: str) -> tuple[dict[str, list[str]], DomainKey]:
    groups = parse_scoring_groups((key_dir / "scoring-groups.md").read_text(encoding="utf-8"))
    key_text = (key_dir / "merged-keys" / f"{domain}-key.md").read_text(encoding="utf-8")
    return groups, parse_domain_key(key_text, groups, domain)
