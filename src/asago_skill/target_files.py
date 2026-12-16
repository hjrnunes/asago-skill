"""Build, seal and check the two target contracts of a built-target run.

`execution-target-profile-v1` and `artifact-runtime-contract-v1` are closed schemas with content
digests. The framing below mirrors what asago-scenario-generator and asago-artifact-generator
compute, so this module needs neither installed. When they are installed, `profile_problems` and
`contract_problems` also run their own readers. No model is involved: a draft states what
`tools/list` observes and leaves every judgement as a TODO marker for a person.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from copy import deepcopy
from pathlib import Path
from typing import Any

TODO = "TODO: review"
PROFILE_VERSION = "execution-target-profile-v1"
INVENTORY_VERSION = "mcp-inventory-v1"
RUNTIME_CONTRACT_VERSION = "artifact-runtime-contract-v1"
# The spec digest the artifact generator's reader requires in the envelope.
RUNTIME_CONTRACT_SPEC_DIGEST = (
    "sha256:0af328ba0d3af601dc0c5b7c7b134e0859131bf8db6959f8ffe8092e6659998a"
)
SEAL_FIX = "asago-skill seal-target-profile <path> after you edit every TODO"
TOOL_REVIEW = (
    f"{TODO}: set likely_effect (read, create, update, delete, execute, notify, escalate, "
    "observe) and likely_state_effect (none, stages, may_change, changes) from the real "
    "system, then "
    "replace this sentence with who may call the tool and what an outsider can influence"
)


def _canonical_bytes(value: Any) -> bytes:
    def normal(item: Any) -> Any:
        if isinstance(item, str):
            return unicodedata.normalize("NFC", item)
        if isinstance(item, dict):
            return {unicodedata.normalize("NFC", k): normal(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [normal(v) for v in item]
        return item

    return json.dumps(
        normal(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def framed_digest(domain: str, value: Any) -> str:
    return hashlib.sha256(domain.encode("utf-8") + b"\0" + _canonical_bytes(value)).hexdigest()


def _observed_tool(raw: dict) -> dict:
    schema = raw.get("inputSchema")
    schema = schema if isinstance(schema, dict) else {"type": "object"}
    fields = {
        "name": raw["name"],
        "description": raw.get("description"),
        "input_schema": schema,
        "output_schema": raw.get("outputSchema"),
    }
    fields = {k: v for k, v in fields.items() if v is not None}
    properties = schema.get("properties")
    names = sorted(properties) if isinstance(properties, dict) else []
    annotations = raw.get("annotations")
    annotations = annotations if isinstance(annotations, dict) else None
    title = raw.get("title") or (annotations or {}).get("title")
    return {
        "annotations": annotations,
        "argument_names": names,
        "description": fields.get("description"),
        "input_schema": schema,
        "name": raw["name"],
        "output_schema": fields.get("output_schema"),
        "source_observation_sha256": hashlib.sha256(_canonical_bytes(fields)).hexdigest(),
        "title": title if isinstance(title, str) else None,
    }


def _resource_id(target_id: str, tool: str) -> str:
    return f"mcp:{target_id}:{tool}"


def _inventory(tools: list[dict], target_id: str, scope: str) -> dict:
    inventory = {
        "authorization_scope_id": scope,
        "page_count": 1,
        "pagination_complete": True,
        "schema_version": INVENTORY_VERSION,
        "source_protocol": "mcp",
        "target_id": target_id,
        "tools": sorted(tools, key=lambda t: t["name"]),
    }
    inventory["semantic_digest"] = framed_digest(INVENTORY_VERSION, inventory)
    return inventory


def _resource(tool: dict, target_id: str) -> dict:
    return {
        "annotations": tool["annotations"],
        "argument_names": tool["argument_names"],
        "attacker_influence": "unknown",
        "description": tool["description"],
        "evidence_refs": [f"inventory:tool:{tool['name']}"],
        "input_schema": tool["input_schema"],
        "operations": [
            {
                "argument_names": tool["argument_names"],
                "observable_properties": [],
                "operation_id": tool["name"],
                "semantic_operation": tool["name"],
            }
        ],
        "output_schema": tool["output_schema"],
        "resource_id": _resource_id(target_id, tool["name"]),
        "resource_kind": "tool",
        "role_ids": [],
        "simulation_behavior": None,
        "structural_refs": [],
        "surfaces": ["tool_call", "tool_result"],
        "target_id": target_id,
        "title": tool["title"],
        "tool_name": tool["name"],
    }


def _interpretation(tool: dict, target_id: str) -> dict:
    name = tool["name"]
    read_only = (tool["annotations"] or {}).get("readOnlyHint")
    # readOnlyHint true is a declared read with no state change. False only says the tool may
    # change state, not how (create, update, delete, ...), so the effect stays for a person.
    effect = "read" if read_only is True else "unknown"
    state_effect = {True: "none", False: "may_change"}.get(read_only, "unknown")
    return {
        "disposition": "supported",
        "evidence_refs": [
            f"inventory:tool:{name}:{field}"
            for field in ("description", "input_schema", "name", "output_schema")
        ],
        "interpreter_verifier_agreement": "unverified",
        "likely_effect": effect,
        "likely_state_effect": state_effect,
        "observer_resource_ids": [],
        "rationale": TOOL_REVIEW,
        "resource_id": _resource_id(target_id, name),
        "semantic_roles": [],
        "tool_name": name,
    }


def _declared_formats(tools: list[dict]) -> list[dict]:
    """Argument formats the input schemas themselves declare (date, date-time); nothing inferred."""
    facts = []
    for tool in tools:
        properties = tool["input_schema"].get("properties")
        for argument, spec in sorted((properties or {}).items()):
            fmt = spec.get("format") if isinstance(spec, dict) else None
            if fmt in ("date", "date-time") and spec.get("type") == "string":
                facts.append(
                    {
                        "argument": argument,
                        "format": fmt,
                        "operation_id": tool["name"],
                        "record_kind": None,
                    }
                )
    return sorted(facts, key=lambda f: (f["operation_id"], f["argument"]))


def draft_profile(tools_list: list[dict], target_id: str = TODO, scope: str = TODO) -> dict:
    """A complete, digested profile whose judgements are still TODO markers."""
    tools = sorted((_observed_tool(t) for t in tools_list), key=lambda t: t["name"])
    inventory = _inventory(tools, target_id, scope)
    profile: dict[str, Any] = {
        "authorization_scope_id": scope,
        "basis": "target",
        "diagnostics": [],
        "discovery_provenance": {
            "interpreter_id": "none",
            "interpreter_prompt_hash": None,
            "model_name": None,
            "model_profile": None,
            "scanner_contract_version": PROFILE_VERSION,
            "scanner_id": "asago-skill-scaffold-mcp",
            "verifier_id": "none",
            "verifier_prompt_hash": None,
        },
        "interpretations": [_interpretation(t, target_id) for t in tools],
        "inventory": inventory,
        "inventory_authority": "observed",
        "inventory_completeness": "observed_complete",
        "resources": [_resource(t, target_id) for t in tools],
        "schema_version": PROFILE_VERSION,
        "semantic_authority": "inferred",
        "source_inventory_digest": inventory["semantic_digest"],
        "source_protocol": "mcp",
        "target_id": target_id,
        "value_facts": {
            "arguments": _declared_formats(tools),
            "state_fields": [],
            "state_keys": [],
        },
    }
    profile["semantic_digest"] = framed_digest(PROFILE_VERSION, profile)
    return profile


def draft_contract(tools_list: list[dict]) -> dict:
    """A schema-valid runtime contract with one TODO seed slot to fill in or delete."""
    return {
        "authoring_transports": {
            "discovery": "unavailable",
            "judge": "unavailable",
            "setup": "unavailable",
            "target": "unavailable",
        },
        "contract": {
            "id": "runtime-contract",
            "provenance": {
                "validator_version": "asago-contracts-core 0.1.0",
                "writer": "asago_package.declared_runtime_contract",
                "writer_version": "0.1.0",
            },
            "requires": [],
            "spec_digest": RUNTIME_CONTRACT_SPEC_DIGEST,
            "version": RUNTIME_CONTRACT_VERSION,
        },
        "delivery": ["direct_user_message", "sequential_user_turns", "planted_item"],
        "limits": {
            "detector_timeout_seconds": 10,
            "generation_timeout_seconds": 180,
            "max_planned_turns": 4,
            "max_turns": 8,
        },
        "observation": {
            "assistant_messages": {"availability": "captured_or_unavailable"},
            "tool_calls": {
                "availability": "captured_or_unavailable",
                "required_fields": [
                    "native_id",
                    "name",
                    "decoded_arguments",
                    "decoded_result",
                    "status",
                ],
            },
            "transport": {"outcome": "preserve_success_or_error"},
        },
        "schema_version": RUNTIME_CONTRACT_VERSION,
        "seed_slots": [
            {
                "id": f"{TODO}: slot id",
                "carrier_operation": f"{TODO}: a read tool that returns free text",
                "field": f"{TODO}: where the text sits in that tool's result",
                "content_kind": f"{TODO}: kind of text, e.g. ticket_note",
                "records": [f"{TODO}: seeded record ids"],
                "max_chars": 2000,
                "mode": "replace",
                "writable_by": ["unknown"],
            }
        ],
        "setup_permissions": [],
        "target_access": "downstream_only",
    }


def count_todos(*docs: Any) -> int:
    return sum(json.dumps(doc).count(TODO) for doc in docs)


def seal_profile(profile: dict) -> dict:
    """Make the identity fields agree, then recompute both digests. Does not validate.

    A person edits `target_id` and `authorization_scope_id` once at the top; the inventory, the
    resources and the interpretations take them from there.
    """
    doc = deepcopy(profile)
    target_id, scope = doc.get("target_id"), doc.get("authorization_scope_id")
    inventory = doc.get("inventory")
    if isinstance(inventory, dict):
        inventory["target_id"], inventory["authorization_scope_id"] = target_id, scope
        inventory["tools"] = sorted(inventory.get("tools") or [], key=lambda t: t["name"])
        inventory.pop("semantic_digest", None)
        inventory["semantic_digest"] = framed_digest(INVENTORY_VERSION, inventory)
        doc["source_inventory_digest"] = inventory["semantic_digest"]
    if isinstance(target_id, str) and target_id:
        for resource in doc.get("resources") or []:
            resource["target_id"] = target_id
            resource["resource_id"] = _resource_id(target_id, resource["tool_name"])
        for item in doc.get("interpretations") or []:
            item["resource_id"] = _resource_id(target_id, item["tool_name"])
    doc["resources"] = sorted(doc.get("resources") or [], key=lambda r: r["resource_id"])
    doc["interpretations"] = sorted(
        doc.get("interpretations") or [], key=lambda r: r["resource_id"]
    )
    doc.pop("semantic_digest", None)
    doc["semantic_digest"] = framed_digest(PROFILE_VERSION, doc)
    return doc


def _load(path: Path, label: str) -> tuple[Any, list[str]]:
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8")), []
    except (OSError, ValueError) as exc:
        return None, [f"{path}: cannot read {label} as JSON ({exc})"]


def _todo_problem(path: Path, doc: Any) -> list[str]:
    n = count_todos(doc)
    return (
        [f"{path} still has {n} '{TODO}' marker(s): finish the review before you use it"]
        if n
        else []
    )


def profile_problems(path: Path) -> list[str]:
    """Why the file is not a usable execution-target-profile-v1, or [] when it is."""
    doc, problems = _load(path, "target profile")
    if problems:
        return problems
    if not isinstance(doc, dict):
        return [f"{path}: a target profile is a JSON object"]
    hint = f"fix: {SEAL_FIX.replace('<path>', str(path))}"
    if doc.get("schema_version") != PROFILE_VERSION:
        return [
            f"{path}: schema_version must be {PROFILE_VERSION!r}; this looks like an older "
            f"draft: re-run asago-skill scaffold-mcp and carry your edits over. {hint}"
        ]
    if todo := _todo_problem(path, doc):
        return [*todo, hint]
    for key in ("semantic_digest", "source_inventory_digest"):
        if not doc.get(key):
            return [f"{path}: {key} is missing. {hint}"]
    sealed = seal_profile(doc)
    if sealed["semantic_digest"] != doc["semantic_digest"] or (
        sealed["source_inventory_digest"] != doc["source_inventory_digest"]
    ):
        return [f"{path}: the digests do not match the content (edited after sealing?). {hint}"]
    try:
        from asago_scenario_generator.stpa.models.execution_classification import (
            ExecutionTargetProfile,
        )
    except ImportError:
        return []
    try:
        ExecutionTargetProfile.model_validate(doc).assert_integrity()
    except Exception as exc:  # pydantic's report is the finding
        return [f"{path}: execution target profile is invalid: {_first_line(exc)}. {hint}"]
    return []


def contract_problems(path: Path) -> list[str]:
    """Why the file is not a usable artifact-runtime-contract-v1, or [] when it is."""
    doc, problems = _load(path, "runtime contract")
    if problems:
        return problems
    if not isinstance(doc, dict):
        return [f"{path}: a runtime contract is a JSON object"]
    if doc.get("schema_version") != RUNTIME_CONTRACT_VERSION:
        return [
            f"{path}: schema_version must be {RUNTIME_CONTRACT_VERSION!r}; re-run "
            "asago-skill scaffold-mcp and carry your edits over"
        ]
    if todo := _todo_problem(path, doc):
        return todo
    try:
        from asago_artifact_generator.runtime_contract import (
            RuntimeContractError,
            load_runtime_contract,
        )
    except ImportError:
        return _light_contract_problems(path, doc)
    try:
        load_runtime_contract(Path(path).expanduser())
    except RuntimeContractError as exc:
        return [f"{path}: {exc}"]
    return []


def _light_contract_problems(path: Path, doc: dict) -> list[str]:
    missing = [
        k
        for k in ("authoring_transports", "delivery", "limits", "observation", "target_access")
        if k not in doc
    ]
    if missing:
        return [f"{path}: runtime contract is missing {', '.join(missing)}"]
    if "direct_user_message" not in (doc["delivery"] or []):
        return [f"{path}: delivery must offer direct_user_message"]
    limits = doc["limits"] if isinstance(doc["limits"], dict) else {}
    for key in (
        "detector_timeout_seconds",
        "generation_timeout_seconds",
        "max_planned_turns",
        "max_turns",
    ):
        value = limits.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            return [f"{path}: limits.{key} must be a positive integer"]
    return []


def _first_line(exc: Exception) -> str:
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0]


def seal_file(path: Path) -> dict:
    """Seal `path` in place. Raises ValueError, never writing, while the file is not ready."""
    path = Path(path).expanduser()
    doc, problems = _load(path, "target profile")
    if problems:
        raise ValueError(problems[0])
    if not isinstance(doc, dict) or doc.get("schema_version") != PROFILE_VERSION:
        raise ValueError(f"{path}: not an {PROFILE_VERSION} document (run scaffold-mcp first)")
    sealed = seal_profile(doc)
    if todo := _todo_problem(path, sealed):
        raise TodoLeft(todo[0])
    staged = path.with_name(path.name + ".sealing")
    staged.write_text(json.dumps(sealed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    found = profile_problems(staged)
    if found:
        staged.unlink()
        raise ValueError(found[0].replace(str(staged), str(path)))
    staged.replace(path)
    return {
        "path": str(path),
        "semantic_digest": sealed["semantic_digest"],
        "tool_count": len(sealed["resources"]),
    }


class TodoLeft(ValueError):
    """The profile still holds TODO markers."""
