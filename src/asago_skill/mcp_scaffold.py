"""Introspect a live MCP server (Streamable HTTP) and draft the target contracts."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

from . import target_files

PROTOCOL_VERSION = "2025-06-18"
TODO = target_files.TODO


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
    return target_files.draft_profile(tools)


def draft_runtime_contract(tools: list[dict]) -> dict:
    return target_files.draft_contract(tools)


def count_todos(*docs: dict) -> int:
    return target_files.count_todos(*docs)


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
        (out / name).write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    todos = count_todos(profile, contract)
    return {
        "command": "scaffold-mcp",
        "url": url,
        "tool_count": len(tools),
        "files": [str(out / name) for name in files],
        "todo_count": todos,
        "needs_review": todos > 0,
        "next": "edit every 'TODO: review' in target-profile.json and runtime-contract.json, "
        "then run: asago-skill seal-target-profile "
        f"{out / 'target-profile.json'}",
    }
