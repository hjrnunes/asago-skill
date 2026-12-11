"""Introspect a live MCP server (Streamable HTTP) and draft the target contracts."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

from . import target_files
from ._mcp_http import MCP_PROTOCOL_VERSION, initialize_payload, json_or_sse, negotiated_version

TODO = target_files.TODO


class McpError(Exception):
    """The endpoint could not be introspected."""


def _parse_body(raw: str) -> dict:
    if not raw.strip():
        return {}
    body = json_or_sse(raw)
    if body is None:
        raise McpError("the response held no JSON-RPC message")
    return body


def _post(
    url: str,
    payload: dict,
    session: str | None,
    timeout: float,
    version: str = MCP_PROTOCOL_VERSION,
) -> tuple[dict, str | None]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": version,
    }
    if session:
        headers["Mcp-Session-Id"] = session
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            raw = response.read().decode("utf-8", "replace")
            body = _parse_body(raw)
            return body, response.headers.get("Mcp-Session-Id") or session
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise McpError(f"{url}: {exc}") from exc


def list_tools(url: str, timeout: float = 15.0) -> list[dict]:
    """initialize, then tools/list with pagination. Returns the tool dicts."""
    init, session = _post(
        url,
        initialize_payload("asago-skill", "0.1.0"),
        None,
        timeout,
    )
    if "error" in init:
        raise McpError(f"initialize failed: {init['error'].get('message', 'error')}")
    version = negotiated_version(init)
    _post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session, timeout, version)
    tools: list[dict] = []
    cursor = None
    for request_id in range(2, 50):
        params = {"cursor": cursor} if cursor else {}
        body, session = _post(
            url,
            {"jsonrpc": "2.0", "id": request_id, "method": "tools/list", "params": params},
            session,
            timeout,
            version,
        )
        if "error" in body:
            raise McpError(f"tools/list failed: {body['error'].get('message', 'error')}")
        result = body.get("result") or {}
        tools += result.get("tools") or []
        cursor = result.get("nextCursor")
        if not cursor:
            return tools
    raise McpError("tools/list paged more than 48 times")


def scaffold(url: str, out: Path, timeout: float = 15.0) -> dict:
    tools = list_tools(url, timeout)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    profile = target_files.draft_profile(tools)
    contract = target_files.draft_contract(tools)
    files = {
        "tools-list.json": {"tools": tools},
        "target-profile.json": profile,
        "runtime-contract.json": contract,
    }
    for name, doc in files.items():
        (out / name).write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    todos = target_files.count_todos(profile, contract)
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
