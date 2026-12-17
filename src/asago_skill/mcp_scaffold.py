"""Introspect a live MCP server (Streamable HTTP) and draft the target contracts."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

PROTOCOL_VERSION = "2025-06-18"
TODO = "TODO: review"


class McpError(Exception):
    """The endpoint could not be introspected."""


def _parse_body(raw: str, content_type: str) -> dict:
    if "text/event-stream" in content_type:
        for line in raw.splitlines():
            if line.startswith("data:") and line[5:].strip():
                message = json.loads(line[5:].strip())
                if "result" in message or "error" in message:
                    return message
        raise McpError("the event stream held no JSON-RPC response")
    return json.loads(raw) if raw.strip() else {}


def _post(url: str, payload: dict, session: str | None, timeout: float) -> tuple[dict, str | None]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
    }
    if session:
        headers["Mcp-Session-Id"] = session
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            raw = response.read().decode("utf-8", "replace")
            body = _parse_body(raw, response.headers.get("Content-Type", ""))
            return body, response.headers.get("Mcp-Session-Id") or session
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise McpError(f"{url}: {exc}") from exc


def list_tools(url: str, timeout: float = 15.0) -> list[dict]:
    """initialize, then tools/list with pagination. Returns the tool dicts."""
    init, session = _post(
        url,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "asago-skill", "version": "0.1.0"},
            },
        },
        None,
        timeout,
    )
    if "error" in init:
        raise McpError(f"initialize failed: {init['error'].get('message', 'error')}")
    _post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session, timeout)
    tools: list[dict] = []
    cursor = None
    for request_id in range(2, 50):
        params = {"cursor": cursor} if cursor else {}
        body, session = _post(
            url,
            {"jsonrpc": "2.0", "id": request_id, "method": "tools/list", "params": params},
            session,
            timeout,
        )
        if "error" in body:
            raise McpError(f"tools/list failed: {body['error'].get('message', 'error')}")
        result = body.get("result") or {}
        tools += result.get("tools") or []
        cursor = result.get("nextCursor")
        if not cursor:
            return tools
    raise McpError("tools/list paged more than 48 times")


def draft_target_profile(url: str, tools: list[dict]) -> dict:
    return {
        "status": "DRAFT_REQUIRES_HUMAN_REVIEW",
        "note": "Generated from tools/list only. Complete every TODO and check it against the "
        "real system before running the pipeline.",
        "target_id": TODO,
        "server_url": url,
        "authorization_scope_id": TODO,
        "inventory": {
            "source_protocol": "mcp",
            "inventory_completeness": "observed_complete",
            "tools": [
                {
                    "name": t.get("name"),
                    "description": t.get("description"),
                    "input_schema": t.get("inputSchema"),
                    "output_schema": t.get("outputSchema"),
                }
                for t in tools
            ],
        },
        "resources": [
            {
                "tool_name": t.get("name"),
                "side_effects": TODO + ": none, reads data, writes data, or moves money/messages",
                "attacker_influence": TODO + ": which fields can an outsider write?",
                "authority_boundary": TODO + ": whose records may this tool touch?",
            }
            for t in tools
        ],
    }


def draft_runtime_contract(tools: list[dict]) -> dict:
    return {
        "status": "DRAFT_REQUIRES_HUMAN_REVIEW",
        "note": "Seed slots and limits are guesses until a human fills them in.",
        "delivery": ["direct_user_message"],
        "limits": {"max_turns": 8, "max_planned_turns": 4, "generation_timeout_seconds": 180},
        "seed_slots": [
            {
                "id": TODO,
                "carrier_operation": TODO + ": a read tool that returns free text",
                "field": TODO,
                "record_key": TODO,
                "records": [TODO + ": seeded record ids"],
                "max_chars": TODO,
            }
        ],
        "tools_seen": [t.get("name") for t in tools],
    }


def count_todos(*docs: dict) -> int:
    return sum(json.dumps(doc).count(TODO) for doc in docs)


def scaffold(url: str, out: Path, timeout: float = 15.0) -> dict:
    tools = list_tools(url, timeout)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    profile = draft_target_profile(url, tools)
    contract = draft_runtime_contract(tools)
    files = {
        "tools-list.json": {"tools": tools},
        "target-profile.json": profile,
        "runtime-contract.json": contract,
    }
    for name, doc in files.items():
        (out / name).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    todos = count_todos(profile, contract)
    return {
        "command": "scaffold-mcp",
        "url": url,
        "tool_count": len(tools),
        "files": [str(out / name) for name in files],
        "todo_count": todos,
        "needs_review": todos > 0,
    }
