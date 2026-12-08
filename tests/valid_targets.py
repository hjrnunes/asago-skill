"""Sealed target files for tests that need init-custom or doctor to accept a built target."""

import json
from pathlib import Path

from asago_skill import target_files

TOOLS = [
    {
        "name": "get_order",
        "description": "Read an order",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "on": {"type": "string", "format": "date"},
            },
        },
    },
    {"name": "refund_order", "description": "Refund an order", "inputSchema": {"type": "object"}},
]


def sealed_profile() -> dict:
    doc = target_files.draft_profile(TOOLS)
    doc["target_id"], doc["authorization_scope_id"] = "acme", "acme-local"
    for item in doc["interpretations"]:
        item.update(rationale="reviewed", likely_effect="read", likely_state_effect="none")
    return target_files.seal_profile(doc)


def valid_profile_text() -> str:
    return json.dumps(sealed_profile(), indent=2, sort_keys=True)


def valid_contract_text() -> str:
    doc = target_files.draft_contract(TOOLS)
    doc["seed_slots"] = [
        {
            "id": "orders.note",
            "carrier_operation": "get_order",
            "field": "note",
            "content_kind": "order_note",
            "records": ["O-1"],
            "max_chars": 500,
            "mode": "replace",
            "writable_by": ["third_party"],
        }
    ]
    return json.dumps(doc, indent=2, sort_keys=True)


def write_valid(directory: Path, profile: str = "tp.json", contract: str = "rc.json") -> None:
    (directory / profile).write_text(valid_profile_text())
    (directory / contract).write_text(valid_contract_text())
