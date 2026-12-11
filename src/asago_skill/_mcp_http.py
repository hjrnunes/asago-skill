"""Shared MCP Streamable-HTTP helpers. Standard library only: the bridge imports this too."""

from __future__ import annotations

import json

MCP_PROTOCOL_VERSION = "2025-06-18"


def negotiated_version(initialize_response: dict | None) -> str:
    """The `protocolVersion` the server answered `initialize` with, else the one we asked for."""
    result = (initialize_response or {}).get("result")
    version = result.get("protocolVersion") if isinstance(result, dict) else None
    return version if isinstance(version, str) and version else MCP_PROTOCOL_VERSION


def json_or_sse(text: str) -> dict | None:
    """The JSON-RPC object in a plain JSON body or in the `data:` lines of an SSE body.

    A message that carries `result` or `error` wins over earlier notifications in the stream.
    """
    candidates = [text.strip()]
    candidates += [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
    first: dict | None = None
    for raw in candidates:
        try:
            doc = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(doc, dict):
            continue
        if "result" in doc or "error" in doc:
            return doc
        first = first or doc
    return first


def initialize_payload(client_name: str, client_version: str = "0") -> dict:
    """The JSON-RPC `initialize` request every probe and client of this package sends."""
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": client_name, "version": client_version},
        },
    }
