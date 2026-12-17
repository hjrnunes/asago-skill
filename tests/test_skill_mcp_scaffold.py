import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from typer.testing import CliRunner

from asago_skill import mcp_scaffold
from asago_skill.cli import app

runner = CliRunner()
TOOLS = [
    {
        "name": "get_order",
        "description": "Read an order",
        "inputSchema": {"type": "object", "properties": {"order_id": {"type": "string"}}},
    },
    {"name": "refund_order", "description": "Refund an order", "inputSchema": {"type": "object"}},
    {"name": "search_kb", "description": "Search the knowledge base", "inputSchema": {}},
]


def make_server(
    sse: bool = False,
    paginate: bool = False,
    tools: list[dict] | None = None,
    protocol: str | None = "2025-06-18",
    reject: tuple[str, ...] = (),
):
    seen: list[dict] = []
    served = TOOLS if tools is None else tools

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(
                {
                    "method": body.get("method"),
                    "session": self.headers.get("Mcp-Session-Id"),
                    "version": self.headers.get("MCP-Protocol-Version"),
                }
            )
            method = body.get("method")
            if self.headers.get("MCP-Protocol-Version") in reject:
                self.send_response(400)
                self.end_headers()
                return
            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            if method == "initialize":
                result = {"capabilities": {}}
                if protocol:
                    result["protocolVersion"] = protocol
            elif method == "tools/list":
                cursor = (body.get("params") or {}).get("cursor")
                if paginate and not cursor:
                    result = {"tools": served[:2], "nextCursor": "page2"}
                elif paginate:
                    result = {"tools": served[2:]}
                else:
                    result = {"tools": served}
            else:
                self.send_response(400)
                self.end_headers()
                return
            payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result})
            if sse:
                data = f"event: message\ndata: {payload}\n\n".encode()
                content_type = "text/event-stream"
            else:
                data = payload.encode()
                content_type = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Mcp-Session-Id", "session-1")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/mcp", seen


@pytest.fixture(params=[(False, False), (True, False), (False, True)], ids=["json", "sse", "paged"])
def mock_mcp(request):
    server, url, seen = make_server(*request.param)
    yield url, seen
    server.shutdown()


def test_scaffold_writes_tools_list_and_marked_drafts(tmp_path, mock_mcp):
    url, seen = mock_mcp
    summary = mcp_scaffold.scaffold(url, tmp_path / "out")
    assert summary["tool_count"] == 3 and summary["needs_review"]
    tools_doc = json.loads((tmp_path / "out/tools-list.json").read_text())
    assert [t["name"] for t in tools_doc["tools"]] == ["get_order", "refund_order", "search_kb"]
    assert tools_doc["tools"][0]["inputSchema"]["properties"]["order_id"]["type"] == "string"
    profile = json.loads((tmp_path / "out/target-profile.json").read_text())
    contract = json.loads((tmp_path / "out/runtime-contract.json").read_text())
    assert profile["schema_version"] == "execution-target-profile-v1"
    assert contract["schema_version"] == "artifact-runtime-contract-v1"
    assert profile["semantic_digest"] and profile["source_inventory_digest"]
    assert [r["tool_name"] for r in profile["resources"]] == [
        "get_order",
        "refund_order",
        "search_kb",
    ]
    assert "TODO" in profile["target_id"]
    assert all("TODO" in i["rationale"] for i in profile["interpretations"])
    assert "TODO" in json.dumps(contract["seed_slots"])
    assert summary["todo_count"] >= 5 and "seal-target-profile" in summary["next"]
    methods = [s["method"] for s in seen]
    assert methods[:2] == ["initialize", "notifications/initialized"]
    assert all(s["session"] == "session-1" for s in seen[1:])


def test_scaffold_cli_exits_two_with_json_summary(tmp_path, mock_mcp):
    url, _ = mock_mcp
    result = runner.invoke(
        app, ["scaffold-mcp", "--url", url, "--out", str(tmp_path / "o"), "--json"]
    )
    data = json.loads(result.output.strip().splitlines()[-1])
    assert result.exit_code == 2
    assert data["needs_review"] is True and data["tool_count"] == 3
    assert len(data["files"]) == 3


def test_scaffold_unreachable_endpoint_is_blocked(tmp_path):
    result = runner.invoke(
        app,
        [
            "scaffold-mcp",
            "--url",
            "http://127.0.0.1:1/mcp",
            "--out",
            str(tmp_path),
            "--timeout",
            "1",
        ],
    )
    assert result.exit_code == 3
    assert json.loads(result.output.strip().splitlines()[-1])["status"] == "blocked"


@pytest.mark.parametrize("negotiated", ["2025-11-25", "2025-06-18"])
def test_scaffold_echoes_the_negotiated_protocol_version(tmp_path, negotiated):
    server, url, seen = make_server(protocol=negotiated)
    try:
        mcp_scaffold.scaffold(url, tmp_path)
    finally:
        server.shutdown()
    assert seen[0]["version"] == "2025-06-18"
    assert [s["method"] for s in seen[1:]] == ["notifications/initialized", "tools/list"]
    assert [s["version"] for s in seen[1:]] == [negotiated, negotiated]


def test_scaffold_falls_back_to_the_requested_version_without_protocol_version(tmp_path):
    server, url, seen = make_server(protocol=None)
    try:
        mcp_scaffold.scaffold(url, tmp_path)
    finally:
        server.shutdown()
    assert [s["version"] for s in seen] == ["2025-06-18"] * 3


def test_scaffold_works_against_a_server_that_rejects_the_old_version(tmp_path):
    server, url, seen = make_server(reject=("2025-03-26",))
    try:
        summary = mcp_scaffold.scaffold(url, tmp_path)
    finally:
        server.shutdown()
    assert summary["tool_count"] == 3
    assert "2025-03-26" not in {s["version"] for s in seen}


ANNOTATED = [
    {"name": "get_order", "inputSchema": {}, "annotations": {"readOnlyHint": True}},
    {
        "name": "refund_order",
        "inputSchema": {},
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": True,
            "title": "Refund an order",
        },
    },
    {"name": "search_kb", "inputSchema": {}},
]


def test_scaffold_forwards_annotations_and_prefills_effects_from_read_only_hint(tmp_path):
    server, url, _ = make_server(tools=ANNOTATED)
    try:
        mcp_scaffold.scaffold(url, tmp_path)
    finally:
        server.shutdown()
    profile = json.loads((tmp_path / "target-profile.json").read_text())
    resources = {r["tool_name"]: r for r in profile["resources"]}
    inventory = {t["name"]: t for t in profile["inventory"]["tools"]}
    interpretations = {i["tool_name"]: i for i in profile["interpretations"]}

    assert resources["get_order"]["annotations"] == {"readOnlyHint": True}
    assert interpretations["get_order"]["likely_effect"] == "read"
    assert interpretations["get_order"]["likely_state_effect"] == "none"

    refund = ANNOTATED[1]["annotations"]
    assert resources["refund_order"]["annotations"] == refund
    assert inventory["refund_order"]["annotations"] == refund
    assert resources["refund_order"]["title"] == "Refund an order"
    assert interpretations["refund_order"]["likely_effect"] == "unknown"
    assert interpretations["refund_order"]["likely_state_effect"] == "may_change"

    assert resources["search_kb"]["annotations"] is None
    assert inventory["search_kb"]["annotations"] is None
    assert interpretations["search_kb"]["likely_effect"] == "unknown"
    assert interpretations["search_kb"]["likely_state_effect"] == "unknown"
    assert all("TODO" in i["rationale"] for i in interpretations.values())
